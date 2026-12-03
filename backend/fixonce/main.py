"""FixOnce API and on-call page. Endpoints follow the shared contract in the war-plan doc.
Run it with `fixonce demo` / `fixonce serve`, or `uvicorn fixonce.main:app`."""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

from .agents import scribe
from .agents.recurrence import followup_row
from .config import settings
from .llm import llm
from .memory import memory
from .models import ACTION_LABELS, Ask, CorrectLesson, Decision, FollowUp, MekoSetting, PromoteLesson
from .notify import notifier
from .orchestrator import orchestrator
from .redact import stats as redaction
from .seed import seed
from .store import store
from .target import target

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("fixonce.api")
WEB_DIR = Path(__file__).resolve().parent / "web"  # shipped inside the package


@asynccontextmanager
async def lifespan(app: FastAPI):
    if memory.mode == "fake-meko" and settings.demo:
        await seed()  # offline demo only; for real Meko run `fixonce seed` once
    if settings.watcher_on:
        orchestrator.start()
    yield


app = FastAPI(title="FixOnce", lifespan=lifespan)


@app.get("/")
def index():
    page = WEB_DIR / "index.html"
    if page.exists():
        return FileResponse(page)
    return {"ok": True, "note": "fixonce/web/index.html not found"}


@app.get("/api/status")
def status():
    return {"meko_enabled": memory.enabled, "meko_backend": memory.mode, "llm": llm.mode,
            "llm_fallbacks": llm.fallbacks, "llm_last_error": llm.last_error,
            "pending_writes": len(memory.pending_writes), "simulation": target.simulation, "chaos": target.supports("chaos"),
            "actions": ACTION_LABELS, "redact": settings.redact, "alert_source": settings.alert_source,
            "auto_apply": settings.auto_apply}


# ---- demo shop passthrough (labelled simulation) ----
@app.post("/chaos/{kind}")
async def chaos(kind: str):
    if not (target.simulation and target.supports("chaos")):
        raise HTTPException(404, "chaos buttons exist only for the demo shop simulation")
    return await target.chaos(kind)


@app.get("/metrics")
async def metrics():
    return await target.metrics()


@app.post("/api/demo/reset")
async def demo_reset():
    """Reset the shop and incidents between demo runs. Memory in Meko is kept.

    Stops the watcher and any fix being checked first: a watcher tick that read the old, broken
    metrics would otherwise open a stale incident right after the reset, and a half-checked fix
    would finish and store a lesson. A fix that already resolved or escalated is only saving its
    lesson and postmortem to Meko, so that one is allowed to finish (up to 20 s)."""
    done = {iid: t for iid, t in fixing.items()
            if (inc := store.get(iid)) and inc.status in ("resolved", "escalated")}
    if done:
        await asyncio.wait(list(done.values()), timeout=20)
    stopping = [t for t in [*fixing.values(), *orchestrator.alert_tasks] if not t.done()]
    if orchestrator._watch_task:
        stopping.append(orchestrator._watch_task)
        orchestrator._watch_task = None
    for task in stopping:
        task.cancel()
    await asyncio.gather(*stopping, return_exceptions=True)
    if target.supports("reset"):
        await target.reset()
    store.clear()
    orchestrator.armed = True
    if settings.watcher_on:
        orchestrator.start()
    return {"ok": True}


# ---- alerts from Prometheus Alertmanager ----
def _alert_sender_allowed(request: Request) -> bool:
    if settings.alert_token:
        sent = request.headers.get("authorization", "")
        return hmac.compare_digest(sent.encode(), f"Bearer {settings.alert_token}".encode())
    try:  # no token: only Alertmanager on this machine or a private network (e.g. the compose network)
        ip = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return request.client is not None and request.client.host in ("testclient", "localhost")
    return ip.is_loopback or ip.is_private


@app.post("/alerts/alertmanager")
async def alertmanager(request: Request):
    """Alertmanager webhook (payload version 4). A firing alert opens an incident, analysed in the
    background, so this returns at once; a resolved alert is logged as the outside confirmation."""
    if not _alert_sender_allowed(request):
        raise HTTPException(403, "alerts need FIXONCE_ALERT_TOKEN, or must come from a private network")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "expected an Alertmanager JSON payload")
    alerts = body.get("alerts") if isinstance(body, dict) else None
    if not isinstance(alerts, list):
        raise HTTPException(400, "expected an Alertmanager payload with an 'alerts' list")
    opened, resolved = [], []
    for alert in alerts:
        if not isinstance(alert, dict):
            continue
        if alert.get("status", body.get("status")) == "resolved":
            inc = await orchestrator.alert_resolved(alert)
            if inc:
                resolved.append(inc.id)
        else:
            inc = orchestrator.open_from_alert(alert)
            if inc:
                opened.append(inc.id)
    return {"opened": opened, "resolved": resolved}


# ---- incidents ----
@app.get("/incidents")
def incidents():
    return [i.model_dump() | {"time_to_fix_s": i.time_to_fix_s} for i in store.all()]


@app.get("/incidents/{incident_id}")
def incident(incident_id: str):
    inc = store.get(incident_id)
    if not inc:
        raise HTTPException(404, "no such incident")
    return inc.model_dump() | {"time_to_fix_s": inc.time_to_fix_s}


@app.get("/incidents/{incident_id}/context")
def incident_context(incident_id: str):
    """Exactly what Meko returned for this incident and what we stored (A4, A5)."""
    inc = store.get(incident_id)
    if not inc:
        raise HTTPException(404, "no such incident")
    return {
        "meko_enabled": inc.meko_enabled,
        "recalled": [i.model_dump() for i in (inc.recall.items if inc.recall else [])],
        "stored": [i.model_dump() for i in inc.stored],
        "worked": inc.recall.worked if inc.recall else [],
        "failed": inc.recall.failed if inc.recall else [],
        "stale": inc.recall.stale if inc.recall else False,
        "learned_on_version": inc.recall.learned_on_version if inc.recall else None,
    }


fixing: dict[str, asyncio.Task] = {}  # incident id -> running apply (held so it is not GC'd)


def _apply_done(incident_id: str, task: asyncio.Task) -> None:
    fixing.pop(incident_id, None)
    if not task.cancelled() and task.exception():
        log.error("apply for %s failed", incident_id, exc_info=task.exception())


@app.post("/incidents/{incident_id}/decision")
async def decision(incident_id: str, body: Decision):
    """"apply" returns at once and checks the fix in the background; the page polls the incident."""
    inc = store.get(incident_id)
    if not inc:
        raise HTTPException(404, "no such incident")
    if body.choice != "apply":
        return await orchestrator.decide(incident_id, body.choice, body.by)
    if incident_id in fixing:
        return {"status": "fixing"}
    if inc.status != "waiting_human" or not inc.proposed_action:
        return {"status": inc.status, "note": "nothing to apply right now"}
    task = asyncio.create_task(orchestrator.decide(incident_id, "apply", body.by))
    fixing[incident_id] = task
    task.add_done_callback(lambda t: _apply_done(incident_id, t))
    return {"status": "fixing"}


@app.post("/incidents/{incident_id}/followup")
async def followup(incident_id: str, body: FollowUp):
    """Open a follow-up for the permanent fix of an incident that keeps coming back (stored in Meko)."""
    try:
        return await orchestrator.followup(incident_id, body.by)
    except KeyError:
        raise HTTPException(404, "no such incident")


@app.get("/followups")
async def followups():
    """Open follow-ups read from Meko. Closing one = DELETE /lessons/{id}."""
    return [followup_row(m) for m in await memory.followups()]


# ---- Meko switch and lessons ----
@app.post("/settings/meko")
def set_meko(body: MekoSetting):
    memory.enabled = body.enabled
    return {"meko_enabled": memory.enabled}


@app.get("/lessons")
async def lessons(promoted: bool | None = None):
    return [i.model_dump() for i in await memory.recent(promoted)]


@app.post("/lessons/{lesson_id}/promote")
async def promote(lesson_id: str, body: PromoteLesson):
    return await orchestrator.promote(lesson_id, body.confirmed_by)


@app.post("/lessons/{lesson_id}/correct")
async def correct(lesson_id: str, body: CorrectLesson):
    return await orchestrator.correct(lesson_id, body.text)


@app.delete("/lessons/{lesson_id}")
async def forget(lesson_id: str):
    return await orchestrator.forget(lesson_id)


@app.get("/api/meko/log")
def meko_log(limit: int = 50):
    """Every Meko call this server made, newest last."""
    return memory.log[-limit:]


@app.get("/api/egress")
def egress(limit: int = 40):
    """What left this machine: every request to Meko and to the LLM, and what redaction masked first.
    Nothing else is sent anywhere (no FixOnce server, no telemetry)."""
    real_meko = memory.mode == "meko"
    meko = [{"t": e["t"], "to": "meko", "op": e["op"], "ok": e["ok"], "note": e["note"]}
            for e in memory.log if real_meko and not e["note"].startswith("skipped")]
    return {
        "destinations": [
            {"name": "Meko", "host": urlparse(settings.meko_url).hostname if real_meko else None,
             "why": "your own datapack: lessons, postmortems, decision traces", "calls": len(meko)},
            {"name": "Gemini", "host": "generativelanguage.googleapis.com" if llm.mode == "gemini" else None,
             "why": "your own key: triage and fix proposals", "calls": len(llm.calls)},
            {"name": "Telegram", "host": "api.telegram.org" if settings.telegram_bot_token else None,
             "why": "your own bot: incident alerts to the on-call",
             "calls": sum(c["to"] == "telegram" for c in notifier.calls)},
            {"name": "Webhook", "host": urlparse(settings.webhook_url).hostname if settings.webhook_url else None,
             "why": "your own Slack / email / pager flow: incident alerts",
             "calls": sum(c["to"] == "webhook" for c in notifier.calls)},
        ],
        "redaction": {"on": settings.redact, "lines": redaction["lines"], "masked": dict(redaction["masked"]),
                      "last": redaction["last"]},
        "recent": sorted(meko + llm.calls + notifier.calls, key=lambda e: e["t"])[-limit:],
    }


@app.post("/ask")
async def ask(body: Ask):
    return await scribe.answer(body.question, store.all())

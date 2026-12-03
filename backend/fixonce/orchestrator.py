"""Runs one incident through the agents:
watch -> triage -> recall (Meko) -> fixer -> human taps -> fix + check -> scribe learns (Meko).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime

from .agents import fixer, recall as recall_agent, scribe, triage as triage_agent
from .config import settings
from .llm import LLMError
from .memory import memory
from .models import ACTION_LABELS, Attempt, Incident, MemoryItem
from .notify import notifier
from .store import store
from .target import target

log = logging.getLogger("fixonce")


class Orchestrator:
    def __init__(self):
        self.armed = True
        self._watch_task: asyncio.Task | None = None
        self._learning: set[asyncio.Task] = set()  # lessons being saved (held so they are not GC'd)
        self._traces: dict[str, asyncio.Task] = {}  # incident id -> last background Meko write, in order
        self.alert_tasks: set[asyncio.Task] = set()  # incidents from Alertmanager being analysed

    def _background(self, inc: Incident, write) -> None:
        """Run a Meko write that the on-call does not wait for (the conversation, decision traces),
        after the previous one for this incident, so traces keep their order."""
        prev = self._traces.get(inc.id)

        async def run():
            if prev:
                await asyncio.gather(prev, return_exceptions=True)
            await write()
        self._traces[inc.id] = asyncio.ensure_future(run())

    def _trace(self, inc: Incident, agent: str, input: str, output: str, reasoning: str,
               plan: list[str] | None = None) -> None:
        self._background(inc, lambda: memory.log_decision(inc.conversation_id, agent, input, output, reasoning, plan))

    async def _written(self, inc: Incident) -> None:
        """Wait for this incident's background writes (the lesson needs its conversation id)."""
        task = self._traces.get(inc.id)
        if task and not task.done():
            await asyncio.gather(task, return_exceptions=True)

    async def _learn(self, inc: Incident) -> None:
        """Save the lesson. The fix has finished by now, so the lesson is real: a demo reset that
        cancels this fix (it drops half-checked fixes) must not cut the save off halfway."""
        await self._written(inc)
        task = asyncio.ensure_future(scribe.learn(inc))
        self._learning.add(task)
        task.add_done_callback(self._learning.discard)
        await asyncio.shield(task)

    # ---- opening and analysing -------------------------------------------------
    def _new_incident(self, **fields) -> Incident:
        inc = Incident(meko_enabled=memory.enabled, simulation=target.simulation, **fields)
        store.save(inc)
        async def start():
            inc.conversation_id = await memory.start_conversation(f"Incident {inc.id} on {inc.service}")
        self._background(inc, start)  # triage does not wait for Meko to open the conversation
        return inc

    async def open_incident(self, metrics: dict) -> Incident:
        inc = self._new_incident(service=metrics.get("service", "checkout"), version=metrics.get("version", ""))
        inc.log("watcher", f"Error rate {round(metrics.get('error_rate', 0) * 100)}%: opened incident")
        await self.analyse(inc, metrics)
        return inc

    # ---- alerts from Alertmanager ---------------------------------------------------
    def _alert_incident(self, key: str) -> Incident | None:
        return next((i for i in store.all() if i.alert and i.alert.get("key") == key), None)

    def open_from_alert(self, alert: dict) -> Incident | None:
        """A firing alert opens one incident (analysed in the background). The same alert sent again
        (Alertmanager repeats it) never opens a second one; an incident already open for the service
        just records the alert."""
        key = alert_key(alert)
        if self._alert_incident(key):
            return None
        labels = alert.get("labels") or {}
        service = labels.get("service") or labels.get("job") or "checkout"
        info = {"key": key, "name": labels.get("alertname", "alert"), "fingerprint": alert.get("fingerprint", ""),
                "status": "firing", "starts_at": alert.get("startsAt", ""), "ends_at": None,
                "summary": (alert.get("annotations") or {}).get("summary", "")}
        active = store.active(service)
        if active:
            active.log("alertmanager", f"{info['name']} is firing too (already handling it)")
            return None
        started = parse_time(alert.get("startsAt"))
        inc = self._new_incident(service=service, source="alertmanager", alert=info, opened_at=started)
        inc.log("alertmanager", f"{info['name']} fired {round(time.time() - started)}s ago"
                + (f": {info['summary']}" if info["summary"] else "") + ". Opened incident")
        task = asyncio.ensure_future(self._analyse_alert(inc))
        self.alert_tasks.add(task)
        task.add_done_callback(self.alert_tasks.discard)
        return inc

    async def _analyse_alert(self, inc: Incident) -> None:
        try:
            metrics = await target.metrics()
            inc.version = metrics.get("version", "")
            await self.analyse(inc, metrics)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # target down etc.: the on-call still sees the incident
            log.warning("alert %s: %s", inc.id, e)
            self._escalate(inc, f"Could not read the service after the alert: {e}")

    async def alert_resolved(self, alert: dict) -> Incident | None:
        """Alertmanager says the alert stopped firing: the outside view agrees the service is healthy."""
        inc = self._alert_incident(alert_key(alert))
        if inc is None or inc.alert.get("status") == "resolved":
            return None
        inc.alert["status"], inc.alert["ends_at"] = "resolved", alert.get("endsAt")
        if inc.status == "resolved":
            inc.log("alertmanager", f"{inc.alert['name']} resolved: Prometheus confirms the fix held")
        else:
            inc.log("alertmanager", f"{inc.alert['name']} resolved while the incident is {inc.status.replace('_', ' ')}")
        if memory.pending_writes:  # the watcher flushes these when healthy; with Prometheus nobody else does
            await memory.flush_pending()
        return inc

    async def analyse(self, inc: Incident, metrics: dict | None = None) -> None:
        inc.status = "investigating"
        metrics = metrics or await target.metrics()
        logs = await target.logs(20)
        deploys = await target.deploys()
        try:
            t = await triage_agent.triage(inc, metrics, logs, deploys)
        except LLMError as e:
            return self._escalate(inc, f"Triage failed: {e}")
        inc.signature, inc.summary = t["signature"], t["summary"]
        inc.log("triage", inc.summary)
        self._trace(inc, "triage", "metrics + logs", inc.signature,
                    "Grouped the alerts into one incident and named its pattern.")

        inc.recall = await recall_agent.recall(inc, metrics.get("version", ""))
        r = inc.recall
        if not r.meko_enabled:
            inc.log("recall", "Meko is OFF: no team memory")
        elif r.error:
            inc.log("recall", f"Meko unreachable ({r.error}); investigating without memory")
        elif r.match:
            inc.log("recall", f"Seen before (confidence {r.confidence}). Worked: {', '.join(r.worked)}."
                    + (f" Made it worse: {', '.join(r.failed)}." if r.failed else "")
                    + (f" Learned on {r.learned_on_version}, now {inc.version}: may be outdated." if r.stale else ""))
        else:
            inc.log("recall", f"No strong match in memory (confidence {r.confidence}); slow path")
        self._trace(inc, "recall", inc.signature, f"match={r.match} worked={r.worked} failed={r.failed}",
                    "Asked Meko before any reasoning.")
        await self._propose(inc, metrics, logs)

    async def _propose(self, inc: Incident, metrics: dict, logs: list[dict]) -> None:
        failed_here = [a.action for a in inc.attempts if a.result == "failed"]
        try:
            p = await fixer.propose(inc, inc.recall, metrics, logs, failed_here)
        except LLMError as e:
            return self._escalate(inc, f"Fixer failed: {e}")
        inc.blocked_reason = p.get("blocked_reason", "")
        if inc.blocked_reason:
            inc.log("fixer", inc.blocked_reason)
        if not p["action"]:
            return self._escalate(inc, p["reason"])
        inc.proposed_action, inc.proposal_reason = p["action"], p["reason"]
        inc.status = "waiting_human"
        inc.log("fixer", f"Proposes: {ACTION_LABELS[p['action']]}. {p['reason']}")
        self._trace(inc, "fixer", inc.signature, p["action"], p["reason"],
                    [f"used memory {m}" for m in p.get("used_memory_ids", [])])
        why_not = auto_apply_blocker(inc)
        if why_not is None:
            inc.log("system", "Applying without waiting: team memory says this exact fix worked before "
                              "(FIXONCE_AUTO_APPLY is on)")
            await self.apply(inc, AUTO)  # status turns to "fixing" before any await: no double apply
            return
        if settings.auto_apply:
            inc.log("system", f"Waiting for a human: {why_not}")
        notifier.emit("incident.proposed", inc)

    # ---- human decisions ---------------------------------------------------------
    async def decide(self, incident_id: str, choice: str, by: str = "on-call") -> dict:
        inc = store.get(incident_id)
        if inc is None:
            raise KeyError(incident_id)
        if choice == "why":
            return {"reason": inc.proposal_reason, "blocked": inc.blocked_reason,
                    "recall": inc.recall.model_dump() if inc.recall else None}
        if choice == "escalate":
            self._escalate(inc, f"{by} escalated to a senior")
            await self._learn(inc)
            return {"status": inc.status}
        if inc.status != "waiting_human" or not inc.proposed_action:
            return {"status": inc.status, "note": "nothing to apply right now"}
        await self.apply(inc, by)
        return {"status": inc.status}

    async def apply(self, inc: Incident, by: str) -> None:
        action = inc.proposed_action
        attempt = Attempt(action=action, approved_by=by)
        inc.attempts.append(attempt)
        inc.status = "fixing"
        if by != AUTO:
            inc.log(by, f"Approved: {ACTION_LABELS[action]}")
        await target.run_action(action)
        ok, rate = await self._check()
        attempt.result = "worked" if ok else "failed"
        attempt.note = f"error rate after {settings.check_seconds:.0f}s: {round(rate * 100)}%"
        inc.log("watcher", f"{ACTION_LABELS[action]} {'worked' if ok else 'did NOT work'} ({attempt.note})")
        self._trace(inc, "fixer", action, attempt.result, attempt.note)
        if ok:
            inc.status, inc.resolved_at = "resolved", time.time()
            inc.log("system", f"Resolved in {inc.time_to_fix_s}s")
            notifier.emit("incident.resolved", inc)
            await self._learn(inc)
            return
        if len(inc.attempts) >= settings.max_fix_attempts:
            self._escalate(inc, f"{len(inc.attempts)} fixes failed")
            await self._learn(inc)
            return
        await self._propose(inc, await target.metrics(), await target.logs(20))

    async def _check(self) -> tuple[bool, float]:
        deadline = time.time() + settings.check_seconds
        rate = 1.0
        while True:
            m = await target.metrics()
            rate = m["error_rate"]
            if time.time() >= deadline:
                return rate < settings.error_threshold, rate
            await asyncio.sleep(min(1.0, settings.check_seconds))

    def _escalate(self, inc: Incident, why: str) -> None:
        inc.status = "escalated"
        inc.proposed_action = None
        inc.log("system", f"Escalated: {why}")
        notifier.emit("incident.escalated", inc)

    # ---- lessons (visible context, A4) -------------------------------------------
    @staticmethod
    def _lesson(lesson_id: str) -> tuple[Incident | None, MemoryItem | None]:
        inc = next((i for i in store.all() if lesson_id in i.lesson_ids), None)
        item = next((s for s in inc.stored if s.id == lesson_id), None) if inc else None
        return inc, item

    async def promote(self, lesson_id: str, by: str) -> dict:
        inc, item = self._lesson(lesson_id)
        result = await memory.promote([lesson_id], inc.conversation_id if inc else None)
        if result is None:
            return {"promoted": None, "error": "Meko did not confirm the promotion (OFF or unreachable)."}
        if item:
            item.promoted = True  # Meko promotion is one-way: the lesson is now locked
        if inc:
            inc.log(by, "Confirmed the fix held: lesson promoted to shared team knowledge")
        return {"promoted": lesson_id}

    async def followup(self, incident_id: str, by: str) -> dict:
        """Open a follow-up for the permanent fix of an incident that keeps coming back, stored in Meko."""
        inc = store.get(incident_id)
        if inc is None:
            raise KeyError(incident_id)
        rec = inc.recall.recurrence if inc.recall else None
        if not memory.enabled:
            return {"followup_id": None, "error": "Meko is OFF: follow-ups live in team memory."}
        if not rec or rec.count < 2 or not rec.permanent_fix:
            return {"followup_id": None, "error": "This incident has not repeated, so there is no permanent fix to follow up."}
        if rec.followup:
            return {"followup_id": rec.followup["id"], "text": rec.followup["text"], "note": "already open"}
        today = time.strftime("%Y-%m-%d")
        nth = rec.count + 1
        text = (f"Follow-up for {inc.service}: {rec.permanent_fix.rstrip('.')}. Opened {today} after the "
                f"{nth}{'th' if 11 <= nth % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(nth % 10, 'th')} "
                f"repeat of: {inc.signature}.")
        await self._written(inc)
        stored = await memory.save_followup(text, {"service": inc.service, "signature": inc.signature,
                                                   "opened_at": today, "incident_id": inc.id}, inc.conversation_id)
        if not stored or not stored[0].id:
            return {"followup_id": None, "error": "Meko did not confirm the follow-up (unreachable; it will retry)."}
        rec.followup = {"id": stored[0].id, "text": text, "opened_at": today}
        inc.log(by, "Opened a follow-up for the permanent fix in team memory")
        return {"followup_id": stored[0].id, "text": text}

    async def forget(self, lesson_id: str) -> dict:
        result = await memory.forget(lesson_id)
        if isinstance(result, dict) and result.get("ok") is False:
            return {"forgotten": None, "error": result["error"]}
        if result is None:
            return {"forgotten": None, "error": "Meko did not confirm: it is OFF, or unreachable and the change is queued."}
        inc, item = self._lesson(lesson_id)
        if inc and item:
            inc.stored.remove(item)
            inc.lesson_ids.remove(lesson_id)
            inc.log("on-call", "Forgot the lesson in Meko")
        return {"forgotten": lesson_id}

    async def correct(self, lesson_id: str, text: str) -> dict:
        result = await memory.correct(lesson_id, text)
        if isinstance(result, dict) and result.get("ok") is False:
            return {"corrected": None, "error": result["error"]}
        if result is None:
            return {"corrected": None, "error": "Meko did not confirm: it is OFF, or unreachable and the change is queued."}
        inc, item = self._lesson(lesson_id)
        if item:
            item.text = text
            inc.log("on-call", "Corrected the lesson in Meko")
        return {"corrected": lesson_id}

    # ---- watcher -----------------------------------------------------------------
    async def watch_once(self) -> Incident | None:
        m = await target.metrics()
        high = m["error_rate"] > settings.error_threshold
        if not high:
            self.armed = True
            if memory.pending_writes:
                await memory.flush_pending()
            return None
        if self.armed and store.active(m["service"]) is None:
            self.armed = False
            return await self.open_incident(m)
        return None

    async def watch_forever(self) -> None:
        while True:
            try:
                await self.watch_once()
            except Exception as e:  # target down etc. Keep watching.
                log.warning("watcher: %s", e)
            await asyncio.sleep(settings.watch_interval_s)

    def start(self) -> None:
        if self._watch_task is None:
            self._watch_task = asyncio.create_task(self.watch_forever())


AUTO = "FixOnce (auto, from memory)"


def auto_apply_blocker(inc: Incident) -> str | None:
    """None when the proposed fix may run without a human; otherwise the reason it may not."""
    r, action = inc.recall, inc.proposed_action
    if not settings.auto_apply:
        return "auto-apply is off"
    if r is None or not r.meko_enabled:
        return "team memory is OFF, so nothing proves this fix"
    if r.error:
        return "team memory was unreachable"
    if not r.match:
        return "no strong match in team memory"
    if action not in r.worked:
        return "team memory does not say this fix worked"
    if action in r.failed:
        return "team memory also says this fix made things worse"
    if r.stale:
        return f"the lesson was learned on {r.learned_on_version}, and the service has changed since"
    if inc.blocked_reason:
        return "a team rule blocked another fix"
    if inc.attempts:
        return "an earlier fix failed on this incident"
    return None


def alert_key(alert: dict) -> str:
    """One alert occurrence: Alertmanager's fingerprint (the label set) plus when it started firing."""
    fp = alert.get("fingerprint") or "|".join(f"{k}={v}" for k, v in sorted((alert.get("labels") or {}).items()))
    return f"{fp}@{alert.get('startsAt', '')}"


def parse_time(value: str | None) -> float:
    """RFC 3339 from Alertmanager (nanoseconds, Z) to epoch seconds. Bad, empty or future values: now."""
    now = time.time()
    if not value:
        return now
    m = re.match(r"^(.*?T\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$", value.strip())
    if not m:
        return now
    frac = (m.group(2) or "")[:7]  # at most microseconds
    tz = m.group(3) or "Z"
    try:
        t = datetime.fromisoformat(m.group(1) + frac + ("+00:00" if tz == "Z" else tz)).timestamp()
    except ValueError:
        return now
    return t if t <= now else now


orchestrator = Orchestrator()

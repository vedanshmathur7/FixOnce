"""Prometheus Alertmanager webhook: a firing alert opens one incident, a resolved alert confirms the fix."""
import asyncio
import copy
import os
import time
from datetime import datetime, timezone

os.environ.update({"MEKO_MODE": "fake", "LLM_MODE": "fake", "CHECK_SECONDS": "0.3",
                   "STORM_SECONDS": "5", "WATCH_INTERVAL_SECONDS": "0"})

import httpx  # noqa: E402
import pytest  # noqa: E402

import fixonce.demo.shop as shop_app  # noqa: E402
from fixonce import main  # noqa: E402
from fixonce.config import settings  # noqa: E402
from fixonce.memory import memory  # noqa: E402
from fixonce.memory.backends import FakeMeko  # noqa: E402
from fixonce.orchestrator import orchestrator, parse_time  # noqa: E402
from fixonce.seed import seed  # noqa: E402
from fixonce.store import store  # noqa: E402
from fixonce.target import HttpTarget, target  # noqa: E402

shop = target.use(HttpTarget("http://shop", transport=httpx.ASGITransport(app=shop_app.app), simulation=True))

STARTED = time.time() - 20


def _rfc3339(t: float) -> str:
    """The way Alertmanager writes times: nanoseconds and a Z."""
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "123Z"


# Trimmed from a real Alertmanager v0.28 webhook body (payload version 4)
FIRING = {
    "version": "4", "groupKey": '{}:{alertname="CheckoutErrorRateHigh", service="checkout"}', "truncatedAlerts": 0,
    "status": "firing", "receiver": "fixonce",
    "groupLabels": {"alertname": "CheckoutErrorRateHigh", "service": "checkout"},
    "commonLabels": {"alertname": "CheckoutErrorRateHigh", "service": "checkout", "severity": "page"},
    "commonAnnotations": {"summary": "Checkout error rate is 41.2% (simulation)"},
    "externalURL": "http://alertmanager:9093",
    "alerts": [{
        "status": "firing",
        "labels": {"alertname": "CheckoutErrorRateHigh", "service": "checkout", "severity": "page"},
        "annotations": {"summary": "Checkout error rate is 41.2% (simulation)"},
        "startsAt": _rfc3339(STARTED), "endsAt": "0001-01-01T00:00:00Z",
        "generatorURL": "http://prometheus:9090/graph?g0.expr=...", "fingerprint": "5d1d1b9b6c6a1f4e",
    }],
}


def _resolved() -> dict:
    body = copy.deepcopy(FIRING)
    body["status"] = body["alerts"][0]["status"] = "resolved"
    body["alerts"][0]["endsAt"] = _rfc3339(time.time())
    return body


def _client(host: str = "172.18.0.5") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app, client=(host, 40000)), base_url="http://api")


@pytest.fixture(autouse=True)
def fresh():
    memory.backend = FakeMeko()
    memory.enabled = True
    store.clear()
    orchestrator.armed = True
    settings.alert_token = ""
    asyncio.run(shop.reset())
    asyncio.run(seed())
    yield
    settings.alert_token = ""


async def _analysed(inc_id: str):
    await asyncio.gather(*orchestrator.alert_tasks)
    return store.get(inc_id)


def test_firing_alert_opens_one_incident_timed_from_startsAt():
    async def go():
        await shop.chaos("db_pool")
        async with _client() as c:
            t0 = time.monotonic()
            r = await c.post("/alerts/alertmanager", json=FIRING)
            assert time.monotonic() - t0 < 0.5          # analysis runs in the background
            assert r.status_code == 200
            opened = r.json()["opened"]
            assert len(opened) == 1
            again = await c.post("/alerts/alertmanager", json=FIRING)  # Alertmanager repeats itself
            assert again.json() == {"opened": [], "resolved": []}

        inc = await _analysed(opened[0])
        assert inc.source == "alertmanager"
        assert inc.alert["name"] == "CheckoutErrorRateHigh" and inc.alert["status"] == "firing"
        assert abs(inc.opened_at - STARTED) < 0.01   # time to fix counts from when the alert started
        assert inc.status == "waiting_human" and inc.proposed_action == "pause_batch_job"
        assert inc.recall.match                       # Meko ON: memory says what worked last time
        assert inc.timeline[0]["who"] == "alertmanager"
        assert len(store.all()) == 1
    asyncio.run(go())


def test_resolved_alert_confirms_the_fix():
    async def go():
        await shop.chaos("db_pool")
        async with _client() as c:
            inc_id = (await c.post("/alerts/alertmanager", json=FIRING)).json()["opened"][0]
            inc = await _analysed(inc_id)
            await orchestrator.decide(inc_id, "apply")
            assert inc.status == "resolved"
            assert inc.time_to_fix_s >= 20               # includes the time before FixOnce heard of it
            r = await c.post("/alerts/alertmanager", json=_resolved())
            assert r.json() == {"opened": [], "resolved": [inc_id]}
            assert inc.alert["status"] == "resolved" and inc.alert["ends_at"]
            assert "Prometheus confirms the fix held" in inc.timeline[-1]["what"]
            again = await c.post("/alerts/alertmanager", json=_resolved())
            assert again.json()["resolved"] == []
    asyncio.run(go())


def test_second_alert_for_a_service_already_being_handled_opens_nothing():
    async def go():
        await shop.chaos("db_pool")
        other = copy.deepcopy(FIRING)
        other["alerts"][0]["labels"]["alertname"] = "CheckoutLatencyHigh"
        other["alerts"][0]["fingerprint"] = "aaaaaaaaaaaaaaaa"
        async with _client() as c:
            first = (await c.post("/alerts/alertmanager", json=FIRING)).json()["opened"][0]
            assert (await c.post("/alerts/alertmanager", json=other)).json()["opened"] == []
        inc = await _analysed(first)
        assert any("CheckoutLatencyHigh is firing too" in e["what"] for e in inc.timeline)
    asyncio.run(go())


def test_alerts_from_outside_need_the_token():
    async def go():
        async with _client("8.8.8.8") as c:
            assert (await c.post("/alerts/alertmanager", json=_resolved())).status_code == 403
        settings.alert_token = "test-token"
        async with _client("172.18.0.5") as c:   # with a token set, even private senders need it
            assert (await c.post("/alerts/alertmanager", json=_resolved())).status_code == 403
            ok = await c.post("/alerts/alertmanager", json=_resolved(), headers={"Authorization": "Bearer test-token"})
            assert ok.status_code == 200
    asyncio.run(go())


def test_bad_payloads_are_refused():
    async def go():
        async with _client() as c:
            assert (await c.post("/alerts/alertmanager", json={"status": "firing"})).status_code == 400
            assert (await c.post("/alerts/alertmanager", content=b"not json")).status_code == 400
    asyncio.run(go())


def test_parse_time():
    assert parse_time("2026-11-03T10:00:00.123456789Z") == pytest.approx(
        datetime(2026, 11, 3, 10, 0, 0, 123456, timezone.utc).timestamp(), abs=1e-6)
    assert parse_time("2020-01-01T00:00:00+05:30") == datetime(2019, 12, 31, 18, 30, tzinfo=timezone.utc).timestamp()
    now = time.time()
    assert parse_time("") >= now and parse_time("garbage") >= now
    assert parse_time("2999-01-01T00:00:00Z") <= time.time()  # a future start is clamped to now

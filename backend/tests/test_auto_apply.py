"""FIXONCE_AUTO_APPLY: a fix runs without a human only when team memory proves it; anything else waits."""
import asyncio
import os

os.environ.update({"MEKO_MODE": "fake", "LLM_MODE": "fake", "CHECK_SECONDS": "0.3",
                   "STORM_SECONDS": "5", "WATCH_INTERVAL_SECONDS": "0"})

import httpx  # noqa: E402
import pytest  # noqa: E402

import fixonce.demo.shop as shop_app  # noqa: E402
from fixonce.config import settings  # noqa: E402
from fixonce.memory import memory  # noqa: E402
from fixonce.memory.backends import FakeMeko  # noqa: E402
from fixonce.orchestrator import AUTO, orchestrator  # noqa: E402
from fixonce.seed import seed  # noqa: E402
from fixonce.store import store  # noqa: E402
from fixonce.target import HttpTarget, target  # noqa: E402

shop = target.use(HttpTarget("http://shop", transport=httpx.ASGITransport(app=shop_app.app), simulation=True))


@pytest.fixture(autouse=True)
def fresh():
    memory.backend = FakeMeko()
    store.clear()
    orchestrator.armed = True
    settings.auto_apply = True
    asyncio.run(shop.reset())
    asyncio.run(seed())
    yield
    settings.auto_apply = False
    memory.enabled = True


async def _incident(meko_on: bool):
    memory.enabled = meko_on
    await shop.chaos("db_pool")
    return await orchestrator.watch_once()


def test_meko_on_known_fix_is_applied_without_a_human():
    inc = asyncio.run(_incident(True))
    assert inc.status == "resolved"
    assert [(a.action, a.approved_by, a.result) for a in inc.attempts] == [("pause_batch_job", AUTO, "worked")]
    assert any("Applying without waiting" in e["what"] for e in inc.timeline)


def test_meko_off_waits_for_a_human():
    inc = asyncio.run(_incident(False))
    assert inc.status == "waiting_human" and not inc.attempts
    assert "team memory is OFF" in inc.timeline[-1]["what"]


def test_stale_lesson_waits_for_a_human():
    async def go():
        memory.enabled = True
        await shop.chaos("db_pool")
        orig = orchestrator._propose

        async def stale_first(inc, metrics, logs):
            inc.recall.stale, inc.recall.learned_on_version = True, "v0.1"
            await orig(inc, metrics, logs)
        orchestrator._propose = stale_first
        try:
            return await orchestrator.watch_once()
        finally:
            orchestrator._propose = orig
    inc = asyncio.run(go())
    assert inc.status == "waiting_human"
    assert "learned on v0.1" in inc.timeline[-1]["what"]


def test_off_by_default_changes_nothing():
    settings.auto_apply = False
    inc = asyncio.run(_incident(True))
    assert inc.status == "waiting_human"
    assert not any("Waiting for a human" in e["what"] for e in inc.timeline)

"""Recall from the Learning Curator's curated datapack (MEKO_RECALL_DATAPACK_ID)."""
import asyncio
import os

os.environ.update({"MEKO_MODE": "fake", "LLM_MODE": "fake", "CHECK_SECONDS": "0.3",
                   "STORM_SECONDS": "5", "WATCH_INTERVAL_SECONDS": "0"})

import httpx  # noqa: E402

from fixonce.agents.recall import _version, recall  # noqa: E402
from fixonce.memory import memory  # noqa: E402
from fixonce.memory.backends import FakeMeko, RealMeko  # noqa: E402
from fixonce.models import Incident, MemoryItem  # noqa: E402
from tests import mock_meko  # noqa: E402

CURATED = ("Curated lesson for checkout, from 9 incidents: when checkout returns 503s because DB connections run out "
           "while the nightly export job runs. Root cause: the export job holds most pool connections. "
           "Worked: pause_batch_job 7/7 times tried. Failed: raise_pool_size 0/3, restart_service 0/2. "
           "Escalated to a senior in 2 of 9 incidents (no safe action fixed it). "
           "Seen from 2026-09-14 to 2026-11-02 in v1.4.2, v1.5.0.")
META = {"kind": "canonical_lesson", "service": "checkout", "worked": ["pause_batch_job"],
        "failed": ["raise_pool_size", "restart_service"], "seen_in_versions": ["v1.4.2", "v1.5.0"]}


def test_search_reads_the_recall_datapack_and_writes_stay_in_the_main_one():
    async def go():
        mock_meko.reset()
        meko = RealMeko("http://meko/mcp", "mko_tkn_test", "dp-ops", recall_datapack_id="dp-curated",
                        transport=httpx.ASGITransport(app=mock_meko.app))
        await meko.add("a lesson", "scribe", {"service": "checkout"}, None)
        await meko.search("checkout 503 pool", "recall")
        sent = dict(mock_meko.STATE["datapacks"][::-1])  # last datapack each tool was sent to
        assert sent["memory_add"] == "dp-ops"
        assert sent["context_search"] == "dp-curated" and sent["knowledgebase_search"] == "dp-curated"
    asyncio.run(go())


def test_curated_lesson_is_read_like_any_lesson():
    async def go():
        memory.backend = FakeMeko()
        memory.enabled = True
        await memory.save_lesson(CURATED, META, None, agent="curator")
        inc = Incident(service="checkout", version="v1.5.0",
                       signature="checkout 503s, DB connections run out while the export job runs")
        r = await recall(inc, "v1.5.0")
        assert r.worked == ["pause_batch_job"]
        assert set(r.failed) == {"raise_pool_size", "restart_service"}
        assert r.learned_on_version == "v1.5.0" and not r.stale   # the newest version it was seen on
    asyncio.run(go())


def test_version_of_a_curated_lesson_without_metadata_is_the_newest():
    assert _version(MemoryItem(text=CURATED)) == "v1.5.0"
    assert _version(MemoryItem(text="Lesson for checkout (v1.4.2), on 2026-09-14: when ... v1.5.0")) == "v1.4.2"

"""Regression (MTTR run, 3 Dec 2026): with a fresh, unpromoted datapack, real Meko scored the decision
traces ~1.0 and the extracted chat memories ~0.8, and gave the lesson a fused `score` of 0.35 (raw cosine
0.70). Recall set its bar from the top item, dropped every lesson, and never matched: 10 of 10 repeat
outages took the slow path. Shapes below are trimmed from that real context_search response."""
import asyncio
import os

os.environ.update({"MEKO_MODE": "fake", "LLM_MODE": "fake"})

from fixonce.agents.recall import recall  # noqa: E402
from fixonce.memory import memory  # noqa: E402
from fixonce.memory.backends import _walk_items  # noqa: E402
from fixonce.models import Incident  # noqa: E402

SIG = "checkout returns 503s because DB connections run out and requests time out waiting for a connection"
LESSON = (f"Lesson for checkout (v1.6), on 2026-12-03: when {SIG}. The fix that worked was pause_batch_job (pause the "
          "running batch/export job). These made it worse or failed: raise_pool_size, restart_service, scale_up.")
RESPONSE = {"results": {
    "conversation": [{"id": "c1", "content": f"{SIG}  match=False worked=[] failed=[]", "score": 0.9999}],
    "memory": [
        {"id": "m1", "memory": "User reports the checkout service is returning HTTP 503 errors because database "
                               "connections are exhausted.", "score": 0.81, "raw_similarity_score": 0.78,
         "metadata": {}},
        {"id": "m2", "memory": LESSON, "score": 0.353, "raw_similarity_score": 0.6997,
         "metadata": {"kind": "lesson", "worked": ["pause_batch_job"], "version": "v1.6",
                      "failed": ["raise_pool_size", "restart_service", "scale_up"]}},
    ],
    "knowledge_base": None}}


class Replay:
    name = "meko"

    async def search(self, query, agent_id, limit=8):
        items = _walk_items(RESPONSE, "memory")
        return sorted(items, key=lambda i: i.score if i.score is not None else -1.0, reverse=True)


def test_an_unpromoted_lesson_still_matches():
    memory.backend, memory.enabled = Replay(), True
    r = asyncio.run(recall(Incident(service="checkout", version="v1.6", signature=SIG), "v1.6"))
    assert r.match and r.confidence == 0.7
    assert r.worked == ["pause_batch_job"]
    assert r.failed == ["raise_pool_size", "restart_service", "scale_up"]
    assert not r.stale

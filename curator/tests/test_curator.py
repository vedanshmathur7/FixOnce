"""Curator tests. No network: a fixed fake embedder and mock HTTP transports stand in for the model and Meko."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import numpy as np
import pytest

from curator import canon as C
from curator.curate import main, split
from curator.lessons import normalize, parse
from curator.meko import ALLOWED_TOOLS, CuratorError, FileReader, MekoReader, MekoWriter

FIXTURE = Path(__file__).parent / "fixtures" / "memories.json"
SOURCE, TARGET, KEY = "src-0000", "tgt-1111", "mko_tkn_SECRET_test_key"
GROUPS = [("typeerror", 0), ("oom", 1), ("memory", 1), ("unknown", 2), ("db", 3), ("database", 3), ("connection", 3)]


def fake_embed(texts: list[str]) -> np.ndarray:
    """One direction per failure kind, plus a small fixed wobble so pairs are similar but not identical."""
    out = []
    for i, t in enumerate(texts):
        v = np.zeros(8)
        v[next((g for word, g in GROUPS if word in t.lower()), 4)] = 1.0
        v[5 + i % 3] = 0.15
        out.append(v)
    return np.array(out)


def lesson_raw(mid: str, text: str, meta: dict | str | None = None) -> dict:
    row = {"id": mid, "memory": text, "created_at": "2026-10-01T00:00:00Z"}
    if meta is not None:
        row["metadata"] = meta
    return row


# ---------- parsing ----------

def test_parses_text_only_scribe_lesson():
    l = parse(lesson_raw("m1", "Lesson for checkout (v1.6), on 2026-10-21: when checkout returns 503s because DB "
                               "connections run out. Root cause (from earlier lessons): the export job holds connections. "
                               "These made it worse or failed: restart_service, scale_up. No safe action fixed it; it "
                               "was escalated to a senior. This was occurrence #7."))
    assert (l.service, l.version, l.date) == ("checkout", "v1.6", "2026-10-21")
    assert l.symptom == "checkout returns 503s because DB connections run out"
    assert l.root_cause == "the export job holds connections"
    assert (l.worked, l.failed, l.escalated, l.occurrence) == ([], ["restart_service", "scale_up"], True, 7)


def test_parses_seeded_format_with_explanations_in_the_failed_list():
    l = parse(lesson_raw("m2", "[seeded demo history] Lesson for checkout (v1.6), on 2026-09-14: when checkout returns "
                               "503s because DB connections run out. The fix that worked was pause_batch_job (pause the "
                               "export job). These made it worse or failed: raise_pool_size (DB hit its connection cap), "
                               "restart_service (reconnect storm)."))
    assert l.worked == ["pause_batch_job"] and l.failed == ["raise_pool_size", "restart_service"]
    assert not l.escalated


def test_metadata_wins_and_may_be_a_json_string():
    meta = {"kind": "lesson", "service": "checkout", "version": "v1.5", "signature": "pool is exhausted",
            "worked": [], "failed": ["scale_up"], "date": "2026-10-15", "incident_id": "inc-9"}
    l = parse(lesson_raw("m3", "free text that does not follow the template", json.dumps(meta)))
    assert (l.symptom, l.version, l.failed, l.escalated, l.incident_id) == \
        ("pool is exhausted", "v1.5", ["scale_up"], True, "inc-9")


@pytest.mark.parametrize("meta,text", [
    ({"kind": "followup"}, "Follow-up for checkout: move the export."),
    ({"kind": "rule"}, "Team rule: never restart checkout during a storm."),
    ({"kind": "canonical_lesson", "service": "checkout"}, "Curated lesson for checkout, from 3 incidents: when x."),
    ({}, "The on-call engineer prefers pausing the export job."),
])
def test_non_lessons_are_left_out(meta, text):
    assert parse(lesson_raw("m", text, meta)) is None


def test_normalize_strips_dates_versions_and_occurrences_only():
    t = "[seeded demo history] Lesson for checkout (v1.6), on 2026-10-02: when pool is full. This was occurrence #3."
    assert normalize(t) == "Lesson for checkout: when pool is full."


# ---------- counting ----------

def _lessons(*rows):
    return [parse(r) for r in rows]


def _db(mid, version, date, worked, failed, service="checkout"):
    return lesson_raw(mid, f"Lesson for {service} ({version}), on {date}: when {service} DB connection pool is exhausted.",
                      {"kind": "lesson", "service": service, "version": version, "date": date,
                       "signature": f"{service} DB connection pool is exhausted", "worked": worked, "failed": failed})


def test_counts_mean_worked_out_of_times_tried_and_escalations_are_separate():
    ls = _lessons(
        _db("a", "v1.4", "2026-10-01", ["pause_batch_job"], ["restart_service"]),
        _db("b", "v1.4", "2026-10-02", ["pause_batch_job"], []),
        _db("c", "v1.6", "2026-10-03", [], ["raise_pool_size", "restart_service", "scale_up"]),  # escalated
        _db("d", "v1.10", "2026-10-04", ["pause_batch_job"], ["scale_up"]),
    )
    c = C.build(ls, [0, 1, 2, 3], fake_embed([l.symptom for l in ls]))
    p = c.actions["pause_batch_job"]
    assert (p.worked, p.failed, p.tried, p.not_tried) == (3, 0, 3, 1)  # never tried in the escalated incident
    r = c.actions["restart_service"]
    assert (r.worked, r.failed, r.not_tried) == (0, 2, 2)
    assert c.escalated == 1 and c.incidents == 4
    assert "pause_batch_job 3/3 times tried" in c.text and "Escalated to a senior in 1 of 4" in c.text
    assert "restart_service 0/2" in c.text


def test_versions_and_dates_are_kept_in_metadata():
    ls = _lessons(_db("a", "v1.9", "2026-10-05", ["pause_batch_job"], []),
                  _db("b", "v1.10", "2026-10-01", ["pause_batch_job"], []),
                  _db("c", "v1.4", "2026-10-09", ["pause_batch_job"], []))
    c = C.build(ls, [0, 1, 2], fake_embed([l.symptom for l in ls]))
    meta = c.metadata(0.85, "complete")
    assert meta["seen_in_versions"] == ["v1.4", "v1.9", "v1.10"]
    assert (meta["first_seen"], meta["last_seen"], meta["occurrences"]) == ("2026-10-01", "2026-10-09", 3)
    assert meta["kind"] == "canonical_lesson" and sorted(meta["source_ids"]) == ["a", "b", "c"]
    assert meta["fingerprint"] == C.fingerprint(["c", "a", "b"])
    assert "v1.4" not in ls[0].embed_text("full")


def test_services_never_share_a_cluster():
    ls = _lessons(_db("a", "v1", "2026-10-01", ["pause_batch_job"], []),
                  _db("b", "v1", "2026-10-02", ["raise_pool_size"], [], service="payments"),
                  _db("c", "v1", "2026-10-03", ["pause_batch_job"], []))
    vectors = np.ones((3, 4))  # identical embeddings: only the service keeps them apart
    clusters = C.cluster(ls, vectors, 0.85)
    assert sorted(map(sorted, clusters)) == [[0, 2], [1]]


def test_complete_linkage_does_not_chain():
    # a~b and b~c are 0.9 similar, a~c only ~0.62: complete linkage must not put all three together.
    a, b = np.array([1.0, 0.0]), np.array([np.cos(0.45), np.sin(0.45)])
    c = np.array([np.cos(0.9), np.sin(0.9)])
    labels = C.cluster_labels(np.array([a, b, c]), 0.85)
    assert len(set(labels)) == 2


# ---------- the whole run ----------

class NoWriter:
    def add(self, *a, **k):
        raise AssertionError("a dry run must not write")


def run(tmp_path, monkeypatch, *args, target=None, writer=None, target_reader=None, source=SOURCE):
    monkeypatch.setenv("MEKO_API_KEY", KEY)
    monkeypatch.setenv("MEKO_DATAPACK_ID", source)
    if target:
        monkeypatch.setenv("MEKO_TARGET_DATAPACK_ID", target)
    else:
        monkeypatch.delenv("MEKO_TARGET_DATAPACK_ID", raising=False)
    report = tmp_path / "report.md"
    code = main(["--env", "/nonexistent", "--report", str(report), *args], embedder=fake_embed,
                reader=FileReader(FIXTURE), writer=writer or NoWriter(), target_reader=target_reader)
    return code, (report.read_text() if report.exists() else "")


def test_dry_run_on_fixture_writes_report_and_nothing_else(tmp_path, monkeypatch, capsys):
    code, md = run(tmp_path, monkeypatch, "--sweep")
    assert code == 0
    assert "DRY RUN (nothing written)" in md
    assert "| Memories fetched (unpromoted) | 21 |" in md and "| Lessons curated | 18 |" in md
    assert "Canonical lessons after | **5**" in md  # db, deploy, oom, unknown on checkout; db on payments
    assert "Threshold sweep" in md and "tokens" in md
    assert "pause_batch_job` | 8 | 0 | 8 | 2 |" in md  # 8/8 when tried; not tried in the 2 escalations
    out = capsys.readouterr()
    assert KEY not in out.out + out.err + md


@pytest.mark.parametrize("args,target,source,msg", [
    (["--apply", "--yes"], None, SOURCE, "needs MEKO_TARGET_DATAPACK_ID"),
    (["--apply", "--yes"], SOURCE, SOURCE, "never writes into the source"),
])
def test_apply_refuses_without_a_separate_target(tmp_path, monkeypatch, capsys, args, target, source, msg):
    code, _ = run(tmp_path, monkeypatch, *args, target=target, source=source)
    assert code == 2 and msg in capsys.readouterr().err


def test_apply_cannot_use_a_file_as_source(tmp_path, monkeypatch, capsys):
    code, _ = run(tmp_path, monkeypatch, "--apply", "--yes", "--from-file", str(FIXTURE), target=TARGET)
    assert code == 2 and "--from-file" in capsys.readouterr().err


class RecordingWriter:
    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    def add(self, text, metadata):
        self.rows.append((text, metadata))
        return f"new-{len(self.rows)}"


class ListReader:
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def memories(self, datapack_id=None):
        self.asked.append(datapack_id)
        return self.rows


def test_apply_writes_each_canonical_lesson_once(tmp_path, monkeypatch):
    w, target = RecordingWriter(), ListReader([])
    code, md = run(tmp_path, monkeypatch, "--apply", "--yes", target=TARGET, writer=w, target_reader=target)
    assert code == 0 and len(w.rows) == 5 and target.asked == [TARGET]
    assert all(m["kind"] == "canonical_lesson" and m["source_ids"] for _, m in w.rows)
    assert "APPLY (wrote to target)" in md and "**Written** to the target as `new-1`" in md

    # Second run: the target now holds those lessons, so nothing is written again.
    again = RecordingWriter()
    stored = [{"id": f"new-{i}", "memory": t, "metadata": json.dumps(m)} for i, (t, m) in enumerate(w.rows, 1)]
    code, md = run(tmp_path, monkeypatch, "--apply", "--yes", target=TARGET, writer=again,
                   target_reader=ListReader(stored))
    assert code == 0 and again.rows == []
    assert md.count("will be skipped") == 5


# ---------- the Meko client ----------

def test_writer_refuses_every_tool_but_conversation_create_and_memory_add():
    sent = []
    w = MekoWriter(KEY, TARGET, transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(500)))
    for tool in ("memory_promote", "memory_delete_by_id", "memory_delete_all", "memory_update", "datapack_delete"):
        with pytest.raises(CuratorError, match="never calls"):
            w.call(tool, {"memory_ids": ["x"]})
    assert sent == [] and ALLOWED_TOOLS == {"conversation_create", "memory_add"}


def test_curator_source_never_names_a_destructive_endpoint():
    src = "".join(p.read_text() for p in (Path(__file__).parents[1]).glob("*.py"))
    for name in ("memory_promote", "promote-memories", "keep-as-memory", "memory_delete", "memory_update"):
        assert name not in src


def mcp_server(calls):
    def handle(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append((body["method"], body.get("params", {}), dict(req.headers)))
        if body["method"] == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {}},
                                  headers={"mcp-session-id": "s1"})
        if "id" not in body:
            return httpx.Response(202)
        tool = body["params"]["name"]
        payload = {"id": "conv-1"} if tool == "conversation_create" else {"results": [{"id": "mem-new"}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"],
                                         "result": {"structuredContent": {"result": json.dumps(payload)}}})
    return httpx.MockTransport(handle)


def test_writer_always_writes_into_the_target_datapack():
    calls = []
    w = MekoWriter(KEY, TARGET, transport=mcp_server(calls))
    assert w.add("Curated lesson ...", {"kind": "canonical_lesson"}) == "mem-new"
    tools = [(p["name"], p["arguments"]) for m, p, _ in calls if m == "tools/call"]
    assert [t for t, _ in tools] == ["conversation_create", "memory_add"]
    assert all(a["datapack_id"] == TARGET for _, a in tools)
    assert tools[1][1]["metadata"] == json.dumps({"kind": "canonical_lesson"})
    with pytest.raises(TypeError):
        w.add("x", {}, datapack_id=SOURCE)


def test_reader_pages_with_get_only_and_keeps_the_key_out_of_errors():
    seen = []

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        page = int(req.url.params["page"])
        rows = [{"id": f"{page}-{i}", "memory": "x"} for i in range(100 if page == 1 else 5)]
        return httpx.Response(200, json={"data": {"memories": rows}})

    got = MekoReader(KEY, transport=httpx.MockTransport(handle)).memories(SOURCE)
    assert len(got) == 105 and {r.method for r in seen} == {"GET"}
    assert seen[0].url.path.endswith("/memories") and seen[0].url.params["datapack_id"] == SOURCE
    assert seen[0].headers["authorization"] == f"Bearer {KEY}" and seen[0].headers["user-agent"]

    denied = MekoReader(KEY, transport=httpx.MockTransport(
        lambda r: httpx.Response(401, json={"data": None, "error": {"code": "UNAUTHORIZED", "message": "bad key"}})))
    with pytest.raises(CuratorError) as e:
        denied.memories(SOURCE)
    assert KEY not in str(e.value) and "401" in str(e.value)


def test_split_keeps_non_lessons_aside():
    lessons, skipped = split(FileReader(FIXTURE).memories())
    assert len(lessons) == 18 and len(skipped) == 3

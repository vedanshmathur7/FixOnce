"""Turn raw Meko memories into Lesson records.

Meko does not document a memory's fields, so this reads them tolerantly. Structured fields come
from the metadata the FixOnce scribe stores with every lesson (kind, service, version, signature,
worked, failed, date, incident_id, occurrence); when a memory has no such metadata, they are parsed
from the scribe's fixed lesson sentence. A memory that is neither is not a lesson, and is left alone.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

TEXT_KEYS = ("memory", "text", "content", "data")
ID_KEYS = ("id", "memory_id")
ACTION_RE = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")  # pause_batch_job, raise_pool_size, ...

_STOP = r"(?=[.,;] (?:root cause|the fix that worked|these made it worse|no safe action|this was occurrence)|\.?\s*$)"
HEADER_RE = re.compile(
    r"lesson for (?P<service>[\w.-]+)(?: \((?P<version>[^)]*)\))?(?:, on (?P<date>\d{4}-\d{2}-\d{2}))?: "
    r"when (?P<symptom>.+?)" + _STOP, re.I | re.S)
ROOT_RE = re.compile(r"root cause[^:]*: (?P<rc>.+?)" + _STOP, re.I | re.S)
WORKED_RE = re.compile(r"the fix that worked was (?P<a>[a-z_]+)", re.I)
FAILED_RE = re.compile(r"these made it worse or failed: (?P<l>.+?)" + _STOP, re.I | re.S)
OCCURRENCE_RE = re.compile(r"occurrence #(?P<n>\d+)", re.I)
ESCALATED_RE = re.compile(r"no safe action fixed it|escalated to a senior", re.I)

# What changes between copies of the same lesson and says nothing about the failure itself.
_NOISE = [
    re.compile(r"\[seeded demo history\]\s*", re.I),
    re.compile(r"\s*\(v?\d+(?:\.\d+)+[^)]*\)"),             # (v1.6)
    re.compile(r",? on \d{4}-\d{2}-\d{2}"),                  # , on 2026-10-02
    re.compile(r"\d{4}-\d{2}-\d{2}"),
    re.compile(r"\bv\d+(?:\.\d+)+\b"),
    re.compile(r"\s*this was occurrence #\d+\.?", re.I),
]


@dataclass
class Lesson:
    id: str
    text: str
    service: str
    symptom: str
    version: str | None = None
    date: str | None = None
    root_cause: str | None = None
    worked: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    escalated: bool = False
    incident_id: str | None = None
    occurrence: int | None = None

    def embed_text(self, mode: str = "symptom") -> str:
        """What gets embedded. `symptom` (default): the failure itself, so incidents of one failure
        cluster together whatever their outcome. `full`: the whole lesson minus dates, versions and
        occurrence numbers."""
        if mode == "full":
            return normalize(self.text)
        return normalize(self.symptom)


def normalize(text: str) -> str:
    for rx in _NOISE:
        text = rx.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _meta(raw: dict) -> dict:
    meta = raw.get("metadata")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except json.JSONDecodeError:
            meta = {}
    if not isinstance(meta, dict):
        return {}
    inner = meta.get("metadata")  # some stores nest the caller's metadata one level down
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except json.JSONDecodeError:
            inner = None
    return {**meta, **inner} if isinstance(inner, dict) else meta


def text_of(raw: dict) -> str | None:
    return next((raw[k] for k in TEXT_KEYS if isinstance(raw.get(k), str) and raw[k].strip()), None)


def id_of(raw: dict) -> str | None:
    return next((str(raw[k]) for k in ID_KEYS if raw.get(k)), None)


def metadata_of(raw: dict) -> dict:
    return _meta(raw)


def _list(v: Any) -> list[str]:
    if isinstance(v, str):
        return [v] if v else []
    return [str(x) for x in v] if isinstance(v, (list, tuple)) else []


def parse(raw: dict) -> Lesson | None:
    """A Lesson, or None when the memory is not a FixOnce lesson (follow-ups, team rules, extracted facts)."""
    text, mid = text_of(raw), id_of(raw)
    if not text or not mid:
        return None
    meta = _meta(raw)
    if meta.get("kind") not in (None, "lesson"):
        return None  # canonical lessons, rules, follow-ups
    head = HEADER_RE.search(text)
    if meta.get("kind") != "lesson" and not head:
        return None

    def from_text(group: str) -> str | None:
        return head.group(group) if head and head.group(group) else None

    service = meta.get("service") or from_text("service")
    symptom = meta.get("signature") or from_text("symptom")
    if not service or not symptom:
        return None
    rc = ROOT_RE.search(text)
    if "worked" in meta or "failed" in meta:
        worked, failed = _list(meta.get("worked")), _list(meta.get("failed"))
    else:
        w = WORKED_RE.search(text)
        worked = [w.group("a")] if w else []
        f = FAILED_RE.search(text)
        failed = ACTION_RE.findall(f.group("l")) if f else []
    occ = meta.get("occurrence")
    if occ is None and (m := OCCURRENCE_RE.search(text)):
        occ = int(m.group("n"))
    created = raw.get("created_at")
    return Lesson(
        id=mid, text=text, service=str(service), symptom=str(symptom).strip().rstrip("."),
        version=meta.get("version") or from_text("version"),
        date=meta.get("date") or from_text("date") or (created[:10] if isinstance(created, str) else None),
        root_cause=rc.group("rc").strip() if rc else None,
        worked=worked, failed=[a for a in failed if a not in worked],
        escalated=not worked and (meta.get("kind") == "lesson" or bool(ESCALATED_RE.search(text))),
        incident_id=meta.get("incident_id"),
        occurrence=int(occ) if occ is not None else None,
    )

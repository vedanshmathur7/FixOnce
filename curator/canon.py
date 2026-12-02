"""Cluster near-duplicate lessons and build one canonical lesson per cluster.

No LLM: every number in a canonical lesson is counted from the source memories it lists.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable, Sequence

import numpy as np

from .lessons import Lesson

MODEL_NAME = "all-MiniLM-L6-v2"
CURATOR_VERSION = 1
Embedder = Callable[[list[str]], np.ndarray]


def sentence_embedder(model_name: str = MODEL_NAME) -> Embedder:
    """Local embeddings. The first run downloads the model (~90 MB); no memory text leaves the machine."""
    from sentence_transformers import SentenceTransformer  # heavy import, only when really embedding

    model = SentenceTransformer(model_name)
    return lambda texts: np.asarray(model.encode(texts, normalize_embeddings=True, show_progress_bar=False))


def _unit(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=float)
    n = np.linalg.norm(v, axis=1, keepdims=True)
    return v / np.where(n == 0, 1, n)


def cluster_labels(vectors: np.ndarray, threshold: float, linkage: str = "complete") -> list[int]:
    """Agglomerative clustering on cosine distance. With complete linkage every pair inside a cluster
    has similarity >= threshold, so a chain of loosely related lessons can never merge into one."""
    if len(vectors) == 1:
        return [0]
    from sklearn.cluster import AgglomerativeClustering

    model = AgglomerativeClustering(n_clusters=None, metric="cosine", linkage=linkage,
                                    distance_threshold=1.0 - threshold)
    return [int(x) for x in model.fit_predict(_unit(vectors))]


def group_by_service(lessons: Sequence[Lesson]) -> dict[str, list[int]]:
    groups: dict[str, list[int]] = defaultdict(list)
    for i, l in enumerate(lessons):
        groups[l.service.lower()].append(i)
    return dict(groups)


def cluster(lessons: Sequence[Lesson], vectors: np.ndarray, threshold: float,
            linkage: str = "complete") -> list[list[int]]:
    """Clusters as lists of lesson indexes. Lessons of different services never share a cluster."""
    out: list[list[int]] = []
    for _, idx in sorted(group_by_service(lessons).items()):
        labels = cluster_labels(vectors[idx], threshold, linkage)
        by_label: dict[int, list[int]] = defaultdict(list)
        for i, lab in zip(idx, labels):
            by_label[lab].append(i)
        out.extend(by_label.values())
    return sorted(out, key=lambda c: (-len(c), lessons[c[0]].service, min(c)))


def tokens(text: str) -> int:
    """Rough token estimate (characters / 4). No tokenizer call, no API."""
    return math.ceil(len(text) / 4)


def fingerprint(source_ids: Sequence[str]) -> str:
    return hashlib.sha256("|".join(sorted(source_ids)).encode()).hexdigest()[:16]


def _version_key(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else x for x in re.split(r"[.\-]", v.lstrip("vV")))


@dataclass
class ActionCount:
    worked: int = 0
    failed: int = 0
    not_tried: int = 0

    @property
    def tried(self) -> int:
        return self.worked + self.failed

    def as_dict(self) -> dict:
        return {"worked": self.worked, "failed": self.failed, "tried": self.tried, "not_tried": self.not_tried}


@dataclass
class Canonical:
    service: str
    symptom: str
    root_cause: str | None
    sources: list[Lesson]
    actions: dict[str, ActionCount]
    escalated: int
    incidents: int
    versions: list[str]
    first_seen: str | None
    last_seen: str | None
    mean_similarity: float
    min_similarity: float
    tokens_before: int = 0
    tokens_after: int = 0
    text: str = ""
    already_in_target: str | None = None  # id of an identical canonical lesson already written
    overlaps_in_target: list[str] = field(default_factory=list)

    @property
    def source_ids(self) -> list[str]:
        return [l.id for l in self.sources]

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.source_ids)

    def worked_actions(self) -> list[tuple[str, ActionCount]]:
        rows = [(a, c) for a, c in self.actions.items() if c.worked]
        return sorted(rows, key=lambda r: (-r[1].worked / r[1].tried, -r[1].tried, r[0]))

    def failed_actions(self) -> list[tuple[str, ActionCount]]:
        rows = [(a, c) for a, c in self.actions.items() if not c.worked and c.failed]
        return sorted(rows, key=lambda r: (-r[1].failed, r[0]))

    def metadata(self, threshold: float, linkage: str) -> dict:
        return {
            "kind": "canonical_lesson",
            "curator_version": CURATOR_VERSION,
            "service": self.service,
            "signature": self.symptom,
            "root_cause": self.root_cause,
            "actions": {a: c.as_dict() for a, c in sorted(self.actions.items())},
            "worked": [a for a, _ in self.worked_actions()],
            "failed": [a for a, _ in self.failed_actions()],
            "escalated": self.escalated,
            "incidents": self.incidents,
            "occurrences": self.incidents,
            "seen_in_versions": self.versions,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "source_ids": self.source_ids,
            "fingerprint": self.fingerprint,
            "threshold": threshold,
            "linkage": linkage,
        }


def _when(c: Canonical) -> str:
    if c.first_seen and c.last_seen and c.first_seen != c.last_seen:
        return f"from {c.first_seen} to {c.last_seen}"
    return f"on {c.first_seen}" if c.first_seen else ""


def render_text(c: Canonical) -> str:
    """The canonical lesson as stored in Meko: short, plain words, every number counted."""
    n = c.incidents
    parts = [f"Curated lesson for {c.service}, from {n} incident{'s' if n != 1 else ''}: when {c.symptom}"]
    if c.root_cause:
        parts.append(f"Root cause: {c.root_cause.rstrip('.')}")
    if worked := c.worked_actions():
        parts.append("Worked: " + ", ".join(f"{a} {x.worked}/{x.tried} times tried" for a, x in worked))
    if failed := c.failed_actions():
        parts.append("Failed: " + ", ".join(f"{a} 0/{x.tried}" for a, x in failed))
    if c.escalated:
        parts.append(f"Escalated to a senior in {c.escalated} of {n} incidents (no safe action fixed it)")
    seen = ", ".join(c.versions)
    parts.append(f"Seen {_when(c)}" + (f" in {seen}" if seen else ""))
    return ". ".join(p for p in parts if p) + "."


def build(lessons: Sequence[Lesson], members: list[int], vectors: np.ndarray) -> Canonical:
    src = sorted((lessons[i] for i in members), key=lambda l: (l.date or "", l.id))
    v = _unit(vectors[members])
    sims = v @ v.T
    k = len(members)
    pair = sims[np.triu_indices(k, 1)] if k > 1 else np.array([1.0])
    # The representative symptom is the medoid: the real wording closest to all the others.
    medoid = lessons[members[int(np.argmax(sims.sum(axis=1)))]]

    # One incident = one lesson, unless two lessons carry the same incident id.
    incidents = len({l.incident_id or l.id for l in src})
    actions: dict[str, ActionCount] = defaultdict(ActionCount)
    for l in src:
        for a in l.worked:
            actions[a].worked += 1
        for a in l.failed:
            actions[a].failed += 1
    for a, c in actions.items():
        c.not_tried = len(src) - c.tried
    roots = Counter(l.root_cause.rstrip(".") for l in src if l.root_cause)
    dates = sorted(l.date for l in src if l.date)
    versions = sorted({l.version for l in src if l.version}, key=_version_key)

    c = Canonical(
        service=medoid.service, symptom=medoid.symptom, root_cause=roots.most_common(1)[0][0] if roots else None,
        sources=src, actions=dict(actions), escalated=sum(1 for l in src if l.escalated), incidents=incidents,
        versions=versions, first_seen=dates[0] if dates else None, last_seen=dates[-1] if dates else None,
        mean_similarity=float(pair.mean()), min_similarity=float(pair.min()),
    )
    c.text = render_text(c)
    c.tokens_before = sum(tokens(l.text) for l in src)
    c.tokens_after = tokens(c.text)
    return c

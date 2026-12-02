"""Learning Curator: merge near-duplicate FixOnce lessons into one canonical lesson per failure.

    python -m curator                    # dry run: reads MEKO_DATAPACK_ID, changes nothing, writes curator/report.md
    python -m curator --sweep            # also shows how the result changes with the threshold
    python -m curator --apply            # writes the canonical lessons as NEW memories into MEKO_TARGET_DATAPACK_ID

Never deletes, updates or promotes anything. --apply refuses to write into the source datapack.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Sequence

import numpy as np

from . import canon as C
from .lessons import Lesson, id_of, metadata_of, parse, text_of
from .meko import API_URL, MCP_URL, CuratorError, FileReader, MekoReader, MekoWriter
from .report import render

HERE = Path(__file__).resolve().parent
SWEEP = (0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95)


def load_env(path: Path) -> None:
    """Minimal .env reader. Values already in the environment win."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        if value:
            os.environ.setdefault(key.strip(), value)


def split(raw: Sequence[dict]) -> tuple[list[Lesson], list[dict]]:
    lessons, skipped = [], []
    for r in raw:
        lesson = parse(r) if isinstance(r, dict) else None
        (lessons.append(lesson) if lesson else skipped.append(r))
    return lessons, skipped


def sweep(lessons: Sequence[Lesson], vectors: np.ndarray, linkage: str) -> list[dict]:
    """How the result changes with the threshold. A good threshold sits in the gap between the lowest
    similarity inside a merged cluster and the highest similarity left between two clusters."""
    unit = C._unit(vectors)
    sims = unit @ unit.T
    service = [l.service.lower() for l in lessons]
    rows = []
    for t in SWEEP:
        clusters = C.cluster(lessons, vectors, t, linkage)
        label = {i: k for k, c in enumerate(clusters) for i in c}
        merged = [c for c in clusters if len(c) > 1]
        inside = [float(sims[np.ix_(c, c)][np.triu_indices(len(c), 1)].min()) for c in merged]
        apart = [float(sims[i, j]) for i in range(len(lessons)) for j in range(i + 1, len(lessons))
                 if service[i] == service[j] and label[i] != label[j]]
        rows.append({"threshold": t, "clusters": len(clusters), "merged": len(merged),
                     "largest": max(len(c) for c in clusters),
                     "min_inside": f"{min(inside):.3f}" if inside else "–",
                     "max_apart": f"{max(apart):.3f}" if apart else "–"})
    return rows


def mark_existing(canon: Sequence[C.Canonical], target_raw: Sequence[dict]) -> None:
    """Idempotency: a cluster whose exact sources were already written is skipped."""
    by_fp: dict[str, str] = {}
    by_text: dict[str, str] = {}
    sources: dict[str, set[str]] = {}
    for r in target_raw:
        mid, meta = id_of(r), metadata_of(r)
        if not mid:
            continue
        if text := text_of(r):
            by_text[" ".join(text.split())] = mid
        if meta.get("kind") == "canonical_lesson":
            if meta.get("fingerprint"):
                by_fp[meta["fingerprint"]] = mid
            sources[mid] = set(meta.get("source_ids") or [])
    for c in canon:
        c.already_in_target = by_fp.get(c.fingerprint) or by_text.get(" ".join(c.text.split()))
        mine = set(c.source_ids)
        c.overlaps_in_target = [m for m, s in sources.items() if s & mine and m != c.already_in_target]


def confirm(n: int, target: str) -> bool:
    if not sys.stdin.isatty():
        return False
    answer = input(f"\nWrite {n} new memor{'ies' if n != 1 else 'y'} into datapack {target}? "
                   "Nothing is deleted or promoted. [y/N] ")
    return answer.strip().lower() in ("y", "yes")


def main(argv: Sequence[str] | None = None, *, embedder: C.Embedder | None = None,
         reader=None, target_reader=None, writer=None) -> int:
    p = argparse.ArgumentParser(prog="python -m curator", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--apply", action="store_true", help="write canonical lessons as NEW memories into the target datapack")
    p.add_argument("--yes", action="store_true", help="with --apply: do not ask before writing")
    p.add_argument("--threshold", type=float, default=0.85, help="cosine similarity to merge (default 0.85)")
    p.add_argument("--linkage", choices=("complete", "average", "single"), default="complete")
    p.add_argument("--embed", choices=("symptom", "full"), default="symptom",
                   help="embed the failure only (default) or the whole lesson minus dates/versions")
    p.add_argument("--sweep", action="store_true", help=f"also cluster at {', '.join(map(str, SWEEP))}")
    p.add_argument("--from-file", metavar="JSON", help="read memories from a JSON file instead of Meko (dry run only)")
    p.add_argument("--report", default=str(HERE / "report.md"), help="where to save the report")
    p.add_argument("--env", default=str(HERE.parent / ".env"), help="the .env file to read")
    a = p.parse_args(argv)
    if not 0 < a.threshold < 1:
        p.error("--threshold must be between 0 and 1")

    load_env(Path(a.env))
    key = os.getenv("MEKO_API_KEY", "")
    source = os.getenv("MEKO_DATAPACK_ID", "")
    target = os.getenv("MEKO_TARGET_DATAPACK_ID", "") or None
    api_url = os.getenv("MEKO_API_URL", API_URL)

    try:
        if a.apply:
            if a.from_file:
                raise CuratorError("--apply reads the live source datapack; it cannot be combined with --from-file")
            if not target:
                raise CuratorError("--apply needs MEKO_TARGET_DATAPACK_ID (the curated datapack, e.g. fixonce-ops-curated)")
            if target == source:
                raise CuratorError("MEKO_TARGET_DATAPACK_ID is the source datapack; --apply never writes into the source")

        if reader is None:
            reader = FileReader(a.from_file) if a.from_file else MekoReader(key, api_url)
        source_label = f"file {a.from_file}" if a.from_file else source
        if not a.from_file and not source:
            raise CuratorError("MEKO_DATAPACK_ID is empty")
        raw = reader.memories(source)
        lessons, skipped = split(raw)
        if raw and not any(text_of(r) for r in raw if isinstance(r, dict)):
            first = next((r for r in raw if isinstance(r, dict)), {})
            raise CuratorError(f"Meko returned {len(raw)} memories but none has text; "
                               f"fields seen: {sorted(first)}. Update TEXT_KEYS in curator/lessons.py.")
        print(f"Fetched {len(raw)} memories from {source_label}: {len(lessons)} lessons, {len(skipped)} left out.",
              file=sys.stderr)

        canon: list[C.Canonical] = []
        rows = None
        if lessons:
            embed = embedder or C.sentence_embedder()
            vectors = np.asarray(embed([l.embed_text(a.embed) for l in lessons]))
            clusters = C.cluster(lessons, vectors, a.threshold, a.linkage)
            canon = [C.build(lessons, members, vectors) for members in clusters]
            rows = sweep(lessons, vectors, a.linkage) if a.sweep else None

        if target and (target_reader or not a.from_file):
            existing = (target_reader or MekoReader(key, api_url)).memories(target)
            mark_existing(canon, existing)

        written: dict[str, str] = {}
        if a.apply:
            todo = [c for c in canon if not c.already_in_target]
            if not todo:
                print("Nothing to write: every canonical lesson is already in the target.", file=sys.stderr)
            elif a.yes or confirm(len(todo), target):
                w = writer or MekoWriter(key, target, os.getenv("MEKO_MCP_URL", MCP_URL))
                for c in todo:
                    written[c.fingerprint] = w.add(c.text, c.metadata(a.threshold, a.linkage)) or "(id not returned)"
                    print(f"wrote {written[c.fingerprint]}  {c.service}: {c.symptom[:70]}", file=sys.stderr)
            else:
                print("Not written (answer was not yes, or no terminal to ask; use --yes).", file=sys.stderr)

        mode = "APPLY (wrote to target)" if written else "DRY RUN (nothing written)"
        md = render(source=source_label, target=target, mode=mode, fetched=len(raw), skipped=skipped, canon=canon,
                    threshold=a.threshold, linkage=a.linkage, embed_mode=a.embed, sweep=rows, written=written,
                    generated_at=time.strftime("%Y-%m-%d %H:%M:%S %Z"))
    except CuratorError as e:
        print(f"curator: {e}", file=sys.stderr)
        return 2

    print(md)
    Path(a.report).write_text(md + "\n")
    print(f"\nSaved {a.report}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

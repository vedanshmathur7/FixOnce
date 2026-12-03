"""The dry-run report, as Markdown (printed and saved to curator/report.md)."""
from __future__ import annotations

from typing import Sequence

from .canon import Canonical
from .lessons import text_of, id_of


def _short(text: str, n: int = 110) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def render(*, source: str, target: str | None, mode: str, fetched: int, skipped: Sequence[dict],
           canon: Sequence[Canonical], threshold: float, linkage: str, embed_mode: str,
           sweep: Sequence[dict] | None = None, written: dict[str, str] | None = None,
           generated_at: str) -> str:
    curated = sum(len(c.sources) for c in canon)
    before = sum(c.tokens_before for c in canon)
    after = sum(c.tokens_after for c in canon)
    merged = [c for c in canon if len(c.sources) > 1]
    new = [c for c in canon if not c.already_in_target]
    L: list[str] = []
    add = L.append

    add("# Learning Curator report\n")
    add(f"- Generated: {generated_at}")
    add(f"- Mode: **{mode}**")
    add(f"- Source datapack: `{source}` (read only)")
    add(f"- Target datapack: `{target}`" if target else "- Target datapack: not set (`MEKO_TARGET_DATAPACK_ID`)")
    add(f"- Clustering: {linkage} linkage, cosine similarity ≥ {threshold}, embedded on `{embed_mode}`, "
        "grouped by service first")
    add("- Token figures are estimates (characters ÷ 4).\n")

    add("## Summary\n")
    add("| | |\n| --- | --- |")
    add(f"| Memories fetched (unpromoted) | {fetched} |")
    add(f"| Lessons curated | {curated} |")
    add(f"| Not lessons, left out | {len(skipped)} |")
    add(f"| Canonical lessons after | **{len(canon)}** ({len(merged)} merged from 2 or more) |")
    add(f"| Lesson context, all sources → canonical | **~{before:,} → ~{after:,} tokens** |")
    if target:
        add(f"| Already in target (same sources) | {len(canon) - len(new)} |")
    add("")

    if sweep:
        add("## Threshold sweep\n")
        add("A good threshold sits in the gap between the two right-hand columns: below the lowest similarity "
            "of two memories merged together, above the highest similarity of two memories kept apart "
            "(same service).\n")
        add("| Similarity ≥ | Canonical lessons | Merged clusters | Largest cluster | Lowest pair merged | Highest pair kept apart |")
        add("| --- | --- | --- | --- | --- | --- |")
        for row in sweep:
            mark = " ←" if abs(row["threshold"] - threshold) < 1e-9 else ""
            add(f"| {row['threshold']:.2f}{mark} | {row['clusters']} | {row['merged']} | {row['largest']} | "
                f"{row['min_inside']} | {row['max_apart']} |")
        add("")

    add("## Canonical lessons\n")
    for n, c in enumerate(canon, 1):
        add(f"### {n}. {c.service}: {_short(c.symptom, 90)}\n")
        add(f"> {c.text}\n")
        add(f"- Context for this failure: **~{c.tokens_before:,} → ~{c.tokens_after:,} tokens** "
            f"({len(c.sources)} memor{'ies' if len(c.sources) != 1 else 'y'} → 1)")
        if len(c.sources) > 1:
            add(f"- Similarity inside the cluster: mean {c.mean_similarity:.3f}, lowest pair {c.min_similarity:.3f}")
        add(f"- Incidents: {c.incidents}; escalated: {c.escalated}; versions: {', '.join(c.versions) or 'unknown'}; "
            f"first seen {c.first_seen or '?'}, last seen {c.last_seen or '?'}")
        add(f"- Fingerprint: `{c.fingerprint}`")
        if c.already_in_target:
            add(f"- Already in the target datapack as `{c.already_in_target}`: will be skipped")
        if c.overlaps_in_target:
            add(f"- Shares sources with older canonical lessons in the target: "
                f"{', '.join(f'`{i}`' for i in c.overlaps_in_target)} (not deleted; check them)")
        if written and c.fingerprint in written:
            add(f"- **Written** to the target as `{written[c.fingerprint]}`")
        if c.actions:
            add("\n| Action | Worked | Failed | Tried | Not tried |\n| --- | --- | --- | --- | --- |")
            for a, x in sorted(c.actions.items(), key=lambda r: (-r[1].worked, -r[1].tried, r[0])):
                add(f"| `{a}` | {x.worked} | {x.failed} | {x.tried} | {x.not_tried} |")
        add("\n<details><summary>Merged memories</summary>\n")
        add("| Memory id | Version | Date | Outcome | Text |\n| --- | --- | --- | --- | --- |")
        for l in c.sources:
            outcome = (f"worked: {', '.join(l.worked)}" if l.worked else "escalated" if l.escalated else "no fix recorded")
            if l.failed:
                outcome += f"; failed: {', '.join(l.failed)}"
            add(f"| `{l.id}` | {l.version or ''} | {l.date or ''} | {outcome} | {_short(l.text).replace('|', '/')} |")
        add("\n</details>\n")

    if skipped:
        add("## Left out (not FixOnce lessons)\n")
        add("Follow-ups, team rules, earlier canonical lessons and memories Meko extracted from conversations "
            "have no worked/failed record, so they are neither merged nor copied.\n")
        add("| Memory id | Text |\n| --- | --- |")
        for raw in skipped:
            add(f"| `{id_of(raw) or '?'}` | {_short(text_of(raw) or '(no text)').replace('|', '/')} |")
        add("")
    return "\n".join(L)

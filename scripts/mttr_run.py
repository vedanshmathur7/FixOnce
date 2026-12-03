#!/usr/bin/env python3
"""MTTR run: break the demo shop N times in a row and record how long each outage lasts.

Drives a running FixOnce over HTTP (standard library only). Each outage:
  POST /chaos/<kind>  ->  wait for the incident (built-in watcher or Prometheus alert)
  ->  if FixOnce waits for a human, approve its proposal (this script stands in for the on-call)
  ->  wait until resolved or escalated  ->  wait for the lesson to be saved  ->  POST /api/demo/reset

Memory is kept between outages, so with Meko ON the later outages can use what the first one taught.
For an honest curve, start from an EMPTY datapack (a fresh MEKO_DATAPACK_ID) and set MAX_FIX_ATTEMPTS
to 4 or more; otherwise the first outage escalates before the textbook order reaches the real fix.

  python scripts/mttr_run.py --runs 10 --meko on  --csv mttr_on.csv
  python scripts/mttr_run.py --runs 10 --meko off --csv mttr_off.csv
  python scripts/mttr_run.py --chart mttr.svg mttr_on.csv mttr_off.csv     # chart only, from CSVs

Every outage is a SIMULATION in the demo shop. The CSV says so in its `simulation` column.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

FIELDS = ["run", "meko", "source", "status", "outage_s", "time_to_fix_s", "attempts", "actions",
          "human_taps", "auto_applied", "recall_match", "lesson_saved", "llm", "llm_fallbacks", "incident_id",
          "simulation"]
APPROVER = "mttr-script (stands in for the on-call)"


class Api:
    def __init__(self, base: str, timeout: float = 30):
        self.base = base.rstrip("/")
        self.timeout = timeout

    def _req(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read() or b"null")

    def get(self, path: str):
        return self._req("GET", path)

    def post(self, path: str, body: dict | None = None):
        return self._req("POST", path, body if body is not None else {})


def wait_for(what: str, check, timeout: float, every: float = 0.5):
    deadline = time.monotonic() + timeout
    while True:
        got = check()
        if got:
            return got
        if time.monotonic() >= deadline:
            raise TimeoutError(f"timed out after {timeout:.0f}s waiting for {what}")
        time.sleep(every)


def one_outage(api: Api, n: int, meko: str, kind: str, human_delay: float, timeout: float) -> dict:
    seen = {i["id"] for i in api.get("/incidents")}
    fallbacks0 = api.get("/api/status").get("llm_fallbacks", 0)
    wait_for("a healthy shop", lambda: api.get("/metrics")["error_rate"] < 0.05, timeout)
    t0 = time.time()
    api.post(f"/chaos/{kind}")
    inc = wait_for("the incident to open", lambda: next(
        (i for i in api.get("/incidents") if i["id"] not in seen), None), timeout)
    iid, taps = inc["id"], 0

    def settled():
        cur = api.get(f"/incidents/{iid}")
        return cur if cur["status"] in ("waiting_human", "resolved", "escalated") else None

    while True:
        inc = wait_for("FixOnce to propose or finish", settled, timeout)
        if inc["status"] != "waiting_human":
            break
        time.sleep(human_delay)
        api.post(f"/incidents/{iid}/decision", {"choice": "apply", "by": APPROVER})
        taps += 1
        wait_for("the fix to start", lambda: api.get(f"/incidents/{iid}")["status"] != "waiting_human"
                 or None, timeout)
    t_end = inc.get("resolved_at") or time.time()

    if inc["meko_enabled"]:  # the next outage should be able to recall this one
        try:
            inc = wait_for("the lesson", lambda: (c := api.get(f"/incidents/{iid}"))["lesson_ids"] and c, 30)
        except TimeoutError:
            inc = api.get(f"/incidents/{iid}")
    if inc.get("source") == "alertmanager":  # a still-firing alert would swallow the next outage
        try:
            wait_for("the alert to resolve", lambda: (api.get(f"/incidents/{iid}").get("alert") or {})
                     .get("status") == "resolved", timeout)
        except TimeoutError:
            print("  note: the alert did not resolve in time; the next outage may be missed", file=sys.stderr)

    attempts = inc["attempts"]
    recall = inc.get("recall") or {}
    st = api.get("/api/status")
    return {
        "run": n, "meko": meko, "source": inc.get("source", "watcher"), "status": inc["status"],
        "outage_s": round(t_end - t0, 1), "time_to_fix_s": inc.get("time_to_fix_s"),
        "attempts": len(attempts), "actions": " > ".join(f"{a['action']}:{a['result']}" for a in attempts),
        "human_taps": taps, "auto_applied": sum(1 for a in attempts if (a.get("approved_by") or "").startswith("FixOnce (auto")),
        "recall_match": bool(recall.get("match")), "lesson_saved": bool(inc["lesson_ids"]),
        # steps the rule-based stand-in answered because the LLM failed (e.g. Gemini 503)
        "llm": st.get("llm"), "llm_fallbacks": st.get("llm_fallbacks", 0) - fallbacks0,
        "incident_id": iid, "simulation": inc.get("simulation", True),
    }


# ---- chart (plain SVG, no dependencies) ----------------------------------------------------------
SERIES = {"on": ("Meko ON", "#257de0", "#338ced"), "off": ("Meko OFF", "#f47230", "#e76624")}


def chart(rows: list[dict], out: Path) -> None:
    modes = [m for m in ("on", "off") if any(r["meko"] == m for r in rows)]
    runs = sorted({int(r["run"]) for r in rows})
    vals = [float(r["outage_s"]) for r in rows]
    top = max(vals + [1.0])
    step = next(s for s in (1, 2, 5, 10, 15, 20, 30, 60, 120, 300, 600, 10**9) if top / s <= 6)
    ymax = step * -(-top // step)
    W, H, L, R, T, B = 760, 380, 56, 16, 64, 48
    pw, ph = W - L - R, H - T - B
    gw = pw / max(1, len(runs))
    bw = min(28.0, (gw - 12) / len(modes))
    y = lambda v: T + ph - v / ymax * ph
    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="system-ui, sans-serif" font-size="12" role="img" aria-labelledby="t d">',
         '<title id="t">Outage length per incident</title>',
         '<desc id="d">Seconds from breaking the demo shop to the fix holding, for each incident in order. Demo shop simulation.</desc>',
         "<style>.bg{fill:#fff}.ink{fill:#191919}.ink2{fill:#666}.grid{stroke:#e7e7e7}.on{fill:#257de0}.off{fill:#f47230}"
         "@media (prefers-color-scheme:dark){.bg{fill:#191919}.ink{fill:#efefef}.ink2{fill:#9c9c9c}.grid{stroke:#303030}"
         ".on{fill:#338ced}.off{fill:#e76624}}</style>",
         f'<rect class="bg" width="{W}" height="{H}"/>',
         f'<text class="ink" x="{L}" y="24" font-size="15" font-weight="600">Seconds to fix, incident by incident</text>',
         f'<text class="ink2" x="{L}" y="42">Same outage each time (demo shop simulation). Lower is better.</text>']
    v = 0.0
    while v <= ymax + 1e-9:
        s.append(f'<line class="grid" x1="{L}" x2="{W - R}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke-width="1"/>')
        s.append(f'<text class="ink2" x="{L - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{v:g}s</text>')
        v += step
    by = {(int(r["run"]), r["meko"]): r for r in rows}
    for gi, n in enumerate(runs):
        x0 = L + gi * gw + (gw - bw * len(modes) - 2 * (len(modes) - 1)) / 2
        s.append(f'<text class="ink2" x="{L + gi * gw + gw / 2:.1f}" y="{H - B + 18}" text-anchor="middle">{n}</text>')
        for mi, m in enumerate(modes):
            r = by.get((n, m))
            if not r:
                continue
            val, x = float(r["outage_s"]), x0 + mi * (bw + 2)
            h = max(0.0, val / ymax * ph)
            how = ("escalated, not fixed" if r["status"] == "escalated" else
                   "applied from memory, no human" if int(r["auto_applied"]) else f"{r['human_taps']} human tap(s)")
            tip = f"Incident {n}, {SERIES[m][0]}: {val:g}s, {r['attempts']} attempt(s), {how}"
            # 4px rounded top, square at the baseline
            rr = min(4.0, h / 2, bw / 2)
            path = (f"M{x:.1f},{y(0):.1f} V{y(val) + rr:.1f} Q{x:.1f},{y(val):.1f} {x + rr:.1f},{y(val):.1f} "
                    f"H{x + bw - rr:.1f} Q{x + bw:.1f},{y(val):.1f} {x + bw:.1f},{y(val) + rr:.1f} V{y(0):.1f} Z")
            s.append(f'<g><title>{tip}</title><rect x="{x:.1f}" y="{T}" width="{bw:.1f}" height="{ph}" fill="transparent"/>'
                     f'<path class="{m}" d="{path}"/></g>')
            if r["status"] == "escalated":
                s.append(f'<text class="ink" x="{x + bw / 2:.1f}" y="{y(val) - 6:.1f}" text-anchor="middle" font-size="11">esc.</text>')
    s.append(f'<text class="ink2" x="{L + pw / 2:.1f}" y="{H - 8}" text-anchor="middle">Incident number</text>')
    lx = W - R
    for m in reversed(modes):  # legend, top right
        label = SERIES[m][0]
        lx -= 22 + 7 * len(label)
        s.append(f'<rect class="{m}" x="{lx}" y="{T - 22}" width="10" height="10" rx="2"/>'
                 f'<text class="ink" x="{lx + 15}" y="{T - 13}">{label}</text>')
    s.append("</svg>")
    out.write_text("\n".join(s) + "\n")


def read_csv(paths: list[str]) -> list[dict]:
    rows = []
    for p in paths:
        with open(p, newline="") as f:
            rows.extend(csv.DictReader(f))
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8000", help="FixOnce base URL")
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--meko", choices=["on", "off"], default="on")
    ap.add_argument("--kind", default="db_pool", help="chaos scenario (db_pool, bad_deploy, memory_leak)")
    ap.add_argument("--human-delay", type=float, default=0.0,
                    help="seconds the stand-in on-call waits before each tap (0 = taps at once, which flatters "
                         "the human-in-the-loop runs)")
    ap.add_argument("--timeout", type=float, default=180)
    ap.add_argument("--csv", help="write the results here")
    ap.add_argument("--chart", help="write an SVG chart here (from this run, or from the CSV files given)")
    ap.add_argument("csv_in", nargs="*", help="with --chart: CSV files from earlier runs")
    a = ap.parse_args(argv)

    if a.chart and a.csv_in:
        chart(read_csv(a.csv_in), Path(a.chart))
        print(f"chart -> {a.chart}")
        return 0

    api = Api(a.url)
    status = api.get("/api/status")
    if not status.get("simulation") or not status.get("chaos"):
        print("This FixOnce is not watching the demo shop simulation; refusing to break anything.", file=sys.stderr)
        return 2
    api.post("/settings/meko", {"enabled": a.meko == "on"})
    print(f"FixOnce at {a.url}: memory={status['meko_backend']}, llm={status['llm']}, "
          f"alerts={status.get('alert_source', 'watcher')}, auto_apply={status.get('auto_apply', False)}, Meko {a.meko.upper()}")
    api.post("/api/demo/reset")

    rows = []
    for n in range(1, a.runs + 1):
        try:
            r = one_outage(api, n, a.meko, a.kind, a.human_delay, a.timeout)
        except (TimeoutError, urllib.error.URLError) as e:
            print(f"  outage {n}: {e}; stopping", file=sys.stderr)
            break
        rows.append(r)
        print(f"  {n:>2}: {r['status']:<9} {r['outage_s']:>6}s  attempts={r['attempts']} taps={r['human_taps']} "
              f"auto={r['auto_applied']} llm_fallbacks={r['llm_fallbacks']}  {r['actions']}", flush=True)
        api.post("/api/demo/reset")

    if a.csv and rows:
        with open(a.csv, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(rows)
        print(f"csv -> {a.csv}")
    if a.chart and rows:
        chart([{k: str(v) for k, v in r.items()} for r in rows], Path(a.chart))
        print(f"chart -> {a.chart}")
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())

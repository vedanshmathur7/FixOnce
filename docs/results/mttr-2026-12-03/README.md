# MTTR run, 3 Dec 2026

The same outage, ten times in a row: the demo shop's DB pool runs out while a batch export job runs
(`/chaos/db_pool`, a SIMULATION). The real fix is `pause_batch_job`; without memory, FixOnce tries the textbook
order (`raise_pool_size`, `restart_service`, `scale_up`) first.

![Seconds to fix, incident by incident](chart.svg)

| | Outage 1 | Outages 2–10, mean (min–max) | Fixes tried, all 10 | Human taps, all 10 |
| --- | --- | --- | --- | --- |
| **Meko ON** | 73.0 s, 4 fixes | **42.8 s** (37.0–53.4), 1 fix each, applied from memory | 13 | **4** |
| **Meko OFF** | 65.4 s, 4 fixes | 64.9 s (59.3–75.0), 4 fixes each | 40 | 40 |

All 20 outages resolved; none escalated.

## Setup

- `docker compose -f docker-compose.yml -f docker-compose.prometheus.yml up`: Prometheus raises
  `CheckoutErrorRateHigh`, Alertmanager calls FixOnce. Outage time runs from the chaos call to the fix holding.
- Real Meko, starting from an **empty** datapack (`fixonce-mttr-test-2026-12-03-b`). Lessons were saved
  as usual and never promoted.
- `FIXONCE_AUTO_APPLY=true`, `MAX_FIX_ATTEMPTS=4`, `CHECK_SECONDS=8` (each fix is watched for 8 s).
- `python scripts/mttr_run.py --runs 10 --meko on|off`. The script approves every proposal at once, standing in
  for the on-call.

## Read with care

- **The human was instant.** A real on-call would think before each of the 40 OFF taps, so this run
  understates the gap. Of the 42.8 s left with memory, about 20 s is Prometheus noticing (`for: 15s` plus
  scrape and evaluation) and 8 s is the fix check.
- **Gemini was overloaded** (HTTP 503, "high demand") all afternoon. The rule-based stand-in answered most
  LLM steps: 31 fallbacks with Meko ON and 50 with Meko OFF (column `llm_fallbacks`). That stand-in proposes
  the same textbook order.
- **One failure, one service, a simulation.** This shows the loop works end to end. It is not a benchmark.
- **The first attempt at this run found a bug.** With real Meko, recall set its bar from the highest-scoring
  item: a past decision trace, at about 1.0. A fresh, unpromoted lesson scored 0.35 (fused hybrid
  score; raw cosine 0.70), so every lesson was filtered out and all ten Meko ON outages took the slow path.
  The fix is commit `4e35003`, with a regression test built from the real response.

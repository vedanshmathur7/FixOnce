# FixOnce

**Every incident, fixed only once.** An on-call teammate that remembers.

At 3 AM, the junior engineer on call should not have to rediscover yesterday's fix. FixOnce
shows what happened last time, what worked, what made it worse, and a suggested action to approve.
Lessons live in [Meko](https://mekodata.ai), ready for the next incident and the next shift.

Built at **hackCBS 9.0 · Meko challenge · Track A**.

[![FixOnce demo: the same outage twice. The second time it is fixed from memory, on the first try, with no human](docs/media/fixonce-demo-teaser.gif)](docs/media/fixonce-demo.mp4)

**▶ [Watch the 103-second demo, with sound](docs/media/fixonce-demo.mp4)**: the live page and real Meko memory
(starting from an empty datapack), with Prometheus alerts and the demo shop simulation. The first outage took
4 fixes; the repeat was fixed from memory on the first try, with no human, and Prometheus confirmed it held.

[Quick start](#quick-start) · [Five-minute demo](#five-minute-demo) · [How Meko is used](#how-meko-is-used-and-why) · [Use your own service](#use-your-own-service) · [Meko feature proposal](docs/feature-proposal.md)

![FixOnce: service health, team memory, recalled evidence and an Apply fix button](docs/ui/laptop-light.png)

*Captured from the local simulation using the clearly labelled offline stand-in, not real Meko.*
[Phone view](docs/ui/phone-light.png) · [Dark theme](docs/ui/laptop-dark.png) · [OFF vs ON comparison](docs/ui/comparison.png) ·
["This is the 3rd time" card](docs/ui/third-time-card.png) · [Fixed moment](docs/ui/fixed-moment.png) ·
[What left this machine](docs/ui/egress-dark.png) · [Memory OFF](docs/ui/memory-off.png)

## Why it exists

Repeated outages often come with a familiar problem: the fix lives in someone's head or an old
chat thread. The person on call starts from zero, including repeating steps that made things worse.
FixOnce puts that experience beside the next decision, with the recalled text visible and a human
in control of applying the fix.

**It runs on your infrastructure.** FixOnce is a Python package with a local web page, not a
FixOnce-hosted service. You choose the watched service, Meko datapack, Gemini key and optional
notification destination. Log messages are masked before agents read them; see [Data and privacy](#data-and-privacy).

## The difference memory makes

The same **DB connections simulation**, observed in our offline smoke test:

| | Memory OFF | Memory ON |
| --- | --- | --- |
| Context | No incident history | Seeded development lesson recalled |
| Action | Raises the connection pool, restarts, then adds replicas | Pauses the export job |
| Tries | 3 unsuccessful attempts | 1 successful attempt |
| Outcome | Handed to a senior | Fixed |

With **real Meko and Gemini** (1 Nov, 5 runs of the same simulation), memory OFF needed 2–3 tries every
time, with wrong fixes first (once handed to a senior); memory ON paused the export job on the first try
every time. In the simulation the export job logs in its own pod, so checkout's logs show only the
symptoms: the cause is something only team memory knows.

This is a reproducible development scenario, not a production benchmark or a real-Meko performance
claim. The real-Meko demo uses lessons returned by Meko. The page shows actual attempts and time to
fix; no example timings are filled in. Model-generated proposals may differ from the built-in rules.

## Quick start

Choose an offline walkthrough or a real-Meko demo. Both Docker paths need **Git and Docker Compose**
(with Docker Desktop running on Windows/macOS). Run these commands from a new clone; `cp` works in
bash and PowerShell. In an existing checkout, keep your current `.env` instead of overwriting it.

### Offline walkthrough — no keys

```bash
git clone https://github.com/vedanshmathur7/FixOnce.git
cd FixOnce
cp .env.example .env
docker compose up --build -d
```

Leave the API keys empty. Open [localhost:8000](http://localhost:8000). The page should say
**Offline stand-in, not Meko** and **Built-in rules**. Seeded history is loaded automatically in
offline demo mode. This mode is for development, not evidence of a live Meko integration.

### Real Meko + Gemini demo — five commands

```bash
git clone https://github.com/vedanshmathur7/FixOnce.git
cd FixOnce
cp .env.example .env
docker compose up --build -d
docker compose exec backend python -m fixonce.seed
```

**Before the fourth command**, edit `.env` and fill in:

| Setting | Value |
| --- | --- |
| `MEKO_API_KEY` | Your Meko API key |
| `MEKO_DATAPACK_ID` | A dedicated product/demo datapack; never the team's `fixonce-build` datapack |
| `GEMINI_API_KEY` | Your Gemini API key |

Seed once per demo datapack. It writes clearly marked **seeded demo history** into Meko; use a demo
datapack rather than seeding a real service's knowledge. Open [localhost:8000](http://localhost:8000)
and check for **Real Meko**, **Gemini**, and any fallback or pending-save warnings.
`GET /api/status` reports the running modes. Keep `.env` out of Git.

### Without Docker

Requires **Python 3.11+**. From the repository root, preferably inside a virtual environment:

```bash
python -m pip install "./backend[gemini]"
fixonce demo --env-file none
```

This runs the page, agents and simulated shop in one process. `--env-file none` skips the repository's
`.env`; it does **not** clear variables already exported in your shell. For an offline run, use a
shell without Meko, Gemini or webhook credentials configured. Use `fixonce demo` to read your `.env`.
If the `fixonce` command is not on PATH, use `python -m fixonce.cli demo --env-file none`.

## Five-minute demo

All Break and Sale controls are labelled **simulation** and only appear for a compatible demo target.

1. **Run without history.** Turn team memory **OFF**, choose **Break: DB connections**, and tap
   **Apply fix** each time a proposal appears. Wait for each check. With the built-in rules,
   three unsuccessful tries end in **Handed to a senior**. With Gemini the guesses vary: it may hand off
   or reach the right fix on a later try, after wrong fixes.
2. **Run with history.** Press **Reset demo**, turn memory **ON**, and break DB connections again.
   Inspect the recalled lesson and the steps that made things worse. Apply the proposed fix and
   wait until the server confirms the result. Applying normally includes an approximately
   eight-second check; a healthy metric alone is not the final outcome.
3. **Compare the results.** The OFF vs ON strip pairs finished incidents with the same pattern
   observed by this page. Keep the page open between runs: Reset clears server incidents but keeps
   this page's comparison; reloading clears the comparison. Displayed times include time spent
   waiting for human approval.
4. **Review what was learned.** Wait for the new stored lesson. Tap **Correct**, edit inline and
   save. Then select **Promote to team**. It appears in **Shared team knowledge** on the
   next refresh and becomes locked. To demonstrate **Forget**, use another fresh, unpromoted
   lesson; do not forget the lesson you intend to promote.
5. **Look for repeats.** When Meko returns enough matching past lessons, the orange repeat card
   shows the observed count, root cause and proposed permanent fix. Select **Create follow-up**
   to save that work in Meko. Open follow-ups remain visible on subsequent matching incidents;
   the quick fix and the permanent fix are separate decisions.
6. **Inspect the evidence.** Open **What left this machine** for destination counts, masking and
   the **Raw request log** (every Meko, Gemini, Telegram and webhook request with its result). Ask **What happened last
   night?** to get a summary from the history available to this instance.

**Reset keeps lessons.** Wait for a lesson to finish saving before resetting. The reset script also
turns memory OFF by default; the page's Reset button leaves the switch as it was.

## How Meko is used (and why)

| Meko use | In FixOnce | Why |
| --- | --- | --- |
| Recall before reasoning | Recall calls `context_search` and `knowledgebase_search` before a fix proposal | Past fixes and failed steps inform the next decision |
| Extracted memories | Scribe saves an incident lesson with `memory_add` | The next shift needs the lesson, not a pile of logs |
| Promotion to shared knowledge | A human confirms the fix held, then `memory_promote` shares it | Verified lessons become team knowledge |
| Sharing across agents and users | Agents and teammates with datapack access can recall promoted lessons | Experience survives the handoff |
| Patterns across incidents | Recall counts matching past incident lessons and reads root causes; permanent-fix follow-ups are stored in Meko and recalled on a repeat | Repeated incidents should lead to fixing the cause, not just repeating a quick fix |
| Documents and decision traces | `artifact_put` stores postmortems; `conversation_add_message` records decisions | Engineers can inspect how a decision was made |

In real mode, the memory panel displays the text returned by Meko. Offline mode is explicitly
labelled as a stand-in. Seeded history is marked. Recalled items show their source and match
strength; a match is evidence to review, not a guarantee. Correct and Forget work on unpromoted
stored lessons; promoted lessons are locked by the current Meko integration.

Our [Meko feature proposal](docs/feature-proposal.md) describes the friction we encountered with
promoted knowledge and proposes revisions, retraction and version-aware recall.

## How it works

```mermaid
flowchart LR
    Service[Your service] --> Watch[Detect a problem]
    Watch --> Triage[Explain what broke]
    Triage --> Recall[Recall lessons from Meko]
    Recall --> Fixer[Propose an allowed fix]
    Fixer --> Human{Human decision}
    Human -->|Apply| Check[Run action and check recovery]
    Human -->|Escalate| Senior[Hand to a senior]
    Check --> Scribe[Save the outcome and lesson]
    Senior --> Scribe
    Scribe --> Meko[(Your Meko datapack)]
    Meko --> Recall
```

The fixer proposes only names from the configured action catalog. A human approves before an
action runs. Team rules can block an action; outdated recalled versions are flagged for review.

## Use your own service

Install from Git; the package is not published to PyPI yet:

```bash
python -m pip install "fixonce[gemini] @ git+https://github.com/vedanshmathur7/FixOnce.git#subdirectory=backend"
fixonce serve --target http://payments.internal:9000
```

Your service or sidecar provides four routes: `GET /metrics`, `GET /logs`, `GET /deploys`, and
`POST /actions/{name}`. Alternatively, supply a Python adapter:

```bash
fixonce serve --target examples.payments_target:Payments
```

Run that example from the repo root; see [the complete adapter](examples/payments_target.py).
You can also embed the page and API in your own Python application:

```python
import fixonce
from examples.payments_target import Payments

app = fixonce.create_app(target=Payments())  # FastAPI app; serve with an ASGI server
```

`serve` disables demo mode by default. Run one instance per target. The [package guide](docs/package.md)
has the full target contract, action catalog, team rules and settings.

### Alerts from Prometheus

If you already page on Prometheus alerts, let Alertmanager open incidents instead of FixOnce's own
watcher. Point a webhook receiver at FixOnce:

```yaml
receivers:
  - name: fixonce
    webhook_configs:
      - url: http://fixonce:8000/alerts/alertmanager
        send_resolved: true
```

and set `FIXONCE_ALERT_SOURCE=prometheus` (this turns the built-in watcher off). A firing alert opens one
incident, and Alertmanager repeating the same alert does not open another. Time to fix counts from the
alert's `startsAt`, so it includes the minutes before FixOnce heard about it. When the alert resolves,
the incident's timeline records that Prometheus confirms the fix held.

The webhook accepts alerts only from loopback or private addresses, unless you set `FIXONCE_ALERT_TOKEN`.
Then every request must send `Authorization: Bearer <token>`; in Alertmanager, that is
`http_config.authorization.credentials_file`.

To try it with the demo shop (scraped at `/prometheus`, rule `CheckoutErrorRateHigh` in
[deploy/prometheus/alerts.yml](deploy/prometheus/alerts.yml)):

```bash
docker compose -f docker-compose.yml -f docker-compose.prometheus.yml up --build
curl -X POST localhost:8000/chaos/db_pool   # the incident opens about 20 s later
```

Prometheus is at http://localhost:9090 and Alertmanager at http://localhost:9093 (both localhost only).

### Let memory apply the fix (optional)

`FIXONCE_AUTO_APPLY=true` lets FixOnce apply a fix without waiting for the on-call, but only when team
memory proves it. Meko must have matched this incident, say this exact fix worked, and never say it made
things worse. The lesson must not be stale (the service version is unchanged), no team rule may have
blocked a fix, and it must be the incident's first attempt. If any check fails, FixOnce waits for a human
and writes the reason in the timeline. With Meko OFF, nothing is ever auto-applied.

### Measure it: time to fix, outage after outage

[`scripts/mttr_run.py`](scripts/mttr_run.py) breaks the demo shop N times in a row against a running
FixOnce, approves proposals as a stand-in on-call, and writes a CSV and an SVG chart. Start from an empty
datapack and set `MAX_FIX_ATTEMPTS=4` or more:

```bash
python scripts/mttr_run.py --runs 10 --meko on  --csv mttr_on.csv
python scripts/mttr_run.py --runs 10 --meko off --csv mttr_off.csv
python scripts/mttr_run.py --chart mttr.svg mttr_on.csv mttr_off.csv
```

First real run (3 Dec 2026, real Meko from an empty datapack, Prometheus alerts, auto-apply on): the first
outage took 4 fixes and 73 s. With Meko ON, outages 2–10 were each fixed on the first try from memory, with
no human: 42.8 s on average. With Meko OFF, every outage took 4 fixes and 4 taps: 64.9 s on average. The
script's on-call taps at once, so a real one would widen the gap. The setup and caveats (Gemini was overloaded,
this is one simulated failure) are in [docs/results/mttr-2026-12-03](docs/results/mttr-2026-12-03/README.md).

![Seconds to fix for outages 1 to 10, Meko ON vs OFF. Demo shop simulation, 3 Dec 2026](docs/results/mttr-2026-12-03/chart.svg)

## Data and privacy

| Data | Destination |
| --- | --- |
| Service metrics, logs and deploys | Read from your configured target. Supported sensitive patterns in log `msg` fields are masked in-process before agents read them when `FIXONCE_REDACT=true` (default) |
| Lessons, postmortems and decision traces | Your configured Meko datapack, using your key, when memory is enabled |
| Model prompts | Gemini using your key, when configured; otherwise built-in rules run locally |
| Incident notifications | Your optional Telegram bot (`TELEGRAM_BOT_TOKEN`, sent to api.telegram.org from your process) and/or `FIXONCE_WEBHOOK_URL`, including incident summaries and outcomes |
| Page assets | Served by your FixOnce instance; no CDN, external fonts or outside images |

There is no FixOnce-operated backend or package telemetry. **Self-hosted does not mean all data stays
local:** configured Meko, Gemini, Telegram, HTTP targets and webhooks can be external destinations. Turning
Meko OFF disables memory use; it does not disable Gemini or notifications.

Masking covers supported email, IP, secret, card and phone patterns in log messages. It is not a
guarantee that arbitrary incident text contains no sensitive data. Review your adapter, inputs and
destinations before connecting a real service. The demo's customer emails and IPs are made up.

The **What left this machine** panel lists instrumented Meko, Gemini, Telegram and webhook requests, masking
counts and the last masked log line. It is an application audit view, not a network packet capture.
Telegram alerts need only a bot token ([Telegram guide](docs/telegram.md)); webhook alerts can be signed using
`FIXONCE_WEBHOOK_SECRET`.

## Learning Curator (merge duplicate lessons)

Every incident writes a lesson, so the same failure piles up as many near-duplicate memories, and recall
fills the context with copies. [`curator/`](curator) merges them into **one canonical lesson per failure**,
with counts taken from the source memories: `pause_batch_job 8/8 times tried`, failures as `0/N`,
escalations counted separately (an incident that never tried an action is counted as *not tried*, not as a
failure), plus `seen_in_versions`, `first_seen`, `last_seen` and the source memory ids. There is no LLM, so
every number traces back to a real memory. Embeddings are local (`all-MiniLM-L6-v2`), so no API cost.

```bash
python3 -m venv curator/.venv && source curator/.venv/bin/activate
pip install torch --index-url https://download.pytorch.org/whl/cpu && pip install -r curator/requirements.txt
python -m curator --sweep      # dry run: reads MEKO_DATAPACK_ID, writes curator/report.md, changes nothing
python -m curator --apply      # writes canonical lessons as NEW memories into MEKO_TARGET_DATAPACK_ID
```

- **Dry run by default.** Reads through `GET /api/v1/memories` (REST, read only); unpromoted memories only.
- **`--apply` writes only to a separate datapack** (`MEKO_TARGET_DATAPACK_ID`, e.g. `fixonce-ops-curated`) and
  refuses when it equals the source, so the original pack stays untouched and the same question can be asked
  of both. It only calls `conversation_create` and `memory_add`; the client refuses any other tool, and there is
  no code path to promote, edit or delete (promotion stays a manual step in the portal). Re-running is safe:
  a cluster already written (same source ids) is skipped.
- `report.md` shows, per cluster, the merged memories, an action table (worked / failed / tried / not tried)
  and the context size before and after (estimated tokens, characters ÷ 4).
- Try it without Meko: `python -m curator --from-file curator/tests/fixtures/memories.json --sweep`
  (synthetic lessons). Tests: `python -m pytest -q curator/tests`.

**Why the threshold is 0.85, and when to change it.** Clustering is agglomerative with *complete* linkage on
cosine similarity, inside each service: every two lessons in a cluster must be at least this similar, so a chain
of loosely related lessons can never merge, and two services never mix. The default, 0.85, is deliberately
conservative. Merging two different failures would put one failure's fix under another's symptom, which is
worse than leaving two copies. The cost is that it under-merges paraphrased lessons. On the synthetic fixture
(18 lessons, 5 real failures, symptoms worded differently by the LLM), different failures were at most **0.61**
similar and copies of one failure at least **0.71**: 0.85 gives 10 lessons, 0.70 gives exactly the 5 failures
(~1,328 → ~343 tokens). `--sweep` prints that gap for your own data (lowest pair merged vs highest pair kept
apart); pick a threshold inside it with `--threshold`.

To have FixOnce recall from the curated pack, set `MEKO_RECALL_DATAPACK_ID` to it. Recall then searches only
that pack, and new lessons are still written to `MEKO_DATAPACK_ID`, so re-run the curator to bring them in.
A curated lesson counts as stale only if the service has moved past the newest version it was seen on.

## Checks and troubleshooting

Run tests from `backend/`:

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```

With a demo already running, use bash (Git Bash on Windows) from the repo root:

```bash
bash scripts/demo_smoke.sh
bash scripts/demo_reset.sh
```

The smoke script changes demo state, runs OFF vs ON and prints `PASS` when the expected scenario
holds. Point it at a demo instance, not a real target. Both scripts accept `FIXONCE_URL`; reset
keeps lessons and defaults to memory OFF. For example in bash:
`FIXONCE_URL=http://localhost:8000 bash scripts/demo_reset.sh on`.

| Symptom | What to check |
| --- | --- |
| Page will not open | Confirm the process or containers are running. For Docker, inspect `docker compose ps` and `docker compose logs backend`. The page uses port 8000 |
| Offline label when real Meko was expected | Check `.env` key names and the product datapack ID; recreate containers after changing environment values (`docker compose up -d --force-recreate`) |
| Gemini unavailable warning | Hover the warning for details. `429 RESOURCE_EXHAUSTED`: the free tier allows about 20 requests per model per day and a full OFF + ON demo uses about 10, so set `GEMINI_MODEL` to another model or enable billing. `503 UNAVAILABLE`: Google is overloaded; retry later. Built-in rules answer meanwhile and the page reports the fallback |
| Saves waiting / memory unavailable | Check Meko connectivity and datapack access. Inspect the Meko calls in **What left this machine → Raw request log**; wait for saves to finish before resetting |
| No matching history | Confirm you seeded the dedicated demo datapack once, memory is ON, and recall calls succeeded |
| Correct or Forget is missing | Promoted lessons are locked. Demonstrate those actions on a fresh lesson before promotion |
| First Docker build fails while downloading | Check the connection and retry the build. Download/build time depends on your machine and network |

Docker Compose exposes the page on port 8000 and binds the simulated shop's debug port 8001 to
localhost only. For deployment, the root [Dockerfile](Dockerfile) and [Render blueprint](render.yaml)
run the in-process demo shop. Configure credentials privately and check your hosting provider's
current settings before a demo.

## Current limits

- Incident history is in process memory: restarting loses incident records; Reset clears them.
  Real-mode lessons already saved to Meko remain there. Offline stand-in memory is lost on restart.
- The OFF/ON comparison is limited to finished incidents observed in the current browser session.
- Promoted lessons cannot be corrected or forgotten through the current integration.
- One target per process. Custom services need an adapter, allowed actions and suitable rules;
  the demo's built-in rules are not a general-purpose production runbook.
- Human approval and an allowed-action catalog do not establish that an action is safe for every
  service. Validate actions and access controls for your deployment.

## Code map

All runtime code ships in `backend/fixonce`:

| Path | Purpose |
| --- | --- |
| `target.py`, `redact.py` | Read the target and mask log messages |
| `agents/`, `orchestrator.py` | Triage, recall, detect recurrence, propose fixes, check outcomes and write lessons |
| `memory/`, `llm.py` | Meko connection and Gemini / built-in rules |
| `main.py`, `web/index.html` | API and the single-file on-call page |
| `demo/shop.py`, `cli.py` | Simulated shop and the `fixonce` command |

Outside the package, [`curator/`](curator) is the Learning Curator (merges duplicate lessons; own requirements).

## Team and presentation

**Vedansh Mathur · Vishal Verma · Vishesh Gupta**

Demo video and slide links will be added when available.

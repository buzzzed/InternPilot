<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/mark.svg">
    <img src="docs/brand/mark-dark.svg" width="28" height="28" alt="">
  </picture>
  InternPilot
</h1>

An autonomous agent that finds internships, scores them against your verified profile, and fills out and
submits applications on the employers' own portals (Greenhouse, Lever, Ashby, SmartRecruiters, Workday).
It runs with **one command**, explains every decision, and stops to ask you whenever an answer is not
already on file.

```bash
./run.sh            # first run sets everything up; then: agent + dashboard at http://127.0.0.1:8765
```

![Explore](docs/screenshots/01-explore.png)

> Screenshots come from the built-in demo (`./run.sh demo`), which uses a synthetic profile and
> simulated employer portals. No real person or company data is shown.

## What it does

| Stage | How |
|---|---|
| **Discover** | Official public job-board APIs (Greenhouse, Lever, Ashby), JSON imports, and an opt-in reader for your own Runway session. Postings are de-duplicated across sources (normalized company, title and city) and marked expired when they disappear or return 404. |
| **Match** | A 0–100 score using your rubric: skills 30, projects/experience 25, education 20, interests 15, location 5, recency 5. Retrieval runs over profile chunks with local embeddings. Claude reviews borderline scores (adjustment bounded to ±10) and checks eligibility. Postings that fail a mandatory requirement are rejected outright: PhD/Master's only, new grad, graduation window, minimum GPA, active clearance, outside the US, wrong term, other-university only. |
| **Decide** | ≥ 85 priority (applied first) · 75–84 auto-apply · 60–74 review queue · < 60 skip. All thresholds are configurable. |
| **Apply** | Playwright drives the real form. It fills the form from your profile and a growing knowledge base of answers you've verified, attaches your resume, and writes open-ended answers with Claude from verified facts only. It then confirms the submission and saves a screenshot and an HTML receipt. |
| **Recover** | Bounded retries with exponential backoff and jitter, a per-source circuit breaker, and saved browser sessions. On a CAPTCHA, login wall, unknown question or attestation it pauses that application, notifies you, and moves on to the next. |
| **Supervise** | Daily cap, minimum score, preferred and excluded companies, locations, search interval, LLM budget, auto-submit switch, dry run, pause/resume, and an emergency stop. |

![What InternPilot entered on an application](docs/screenshots/06-application-detail.png)

## Architecture

```mermaid
flowchart LR
    subgraph Sources
      GH[Greenhouse API]; LV[Lever API]; AB[Ashby API]; RW[Runway, opt-in]; JS[JSON import]
    end
    Sources --> D[Discovery Agent<br/>sanitize · dedupe · expire · breaker]
    D --> DB[(SQLite WAL / PostgreSQL<br/>SQLAlchemy · Alembic<br/>17-state lifecycle · submit intents)]
    P[Profile Agent<br/>verified facts · KB · retrieval] --> M
    DB --> M[Matching Agent<br/>rubric · local embeddings<br/>eligibility rules · Haiku review]
    M --> S{Supervisor<br/>policy · caps · pause/stop<br/>restart recovery}
    S -->|≥ auto threshold| W[Worker pool<br/>async · N browser contexts<br/>per-domain limits · memory cap]
    W --> A[Application Agent<br/>Playwright state machine]
    S -->|review band| X[Dashboard: Explore<br/>Apply · Apply selected · Apply all]
    X -->|queued| W
    S -->|needs a person| H[Dashboard: Needs Attention]
    A --> F[Form engine<br/>scan · decide · fill]
    F --> R[Response Agent<br/>Opus · grounded answers<br/>exact + semantic caches]
    A --> V[Verification Agent<br/>confirmation · receipts]
    A --> E[Error Recovery<br/>retry · backoff · breaker]
    F -->|unknown / sensitive| H
    H -->|your answer → KB| P
    DB -->|SSE tail| UI[React dashboard<br/>FastAPI · live events]
```

Code map:

| Path | Role |
|---|---|
| `internpilot/agents/discovery.py` | Discovery Agent |
| `internpilot/agents/profile.py` | Profile Agent: profile schema, deterministic answers, KB, option matching |
| `internpilot/agents/matching.py` | Matching Agent: rubric, eligibility rules, LLM review |
| `internpilot/agents/application.py` | Application Agent: per-portal state machine |
| `internpilot/agents/responses.py` | Response Generation Agent |
| `internpilot/agents/verification.py` | Verification Agent |
| `internpilot/agents/recovery.py` | Error Recovery: retries, backoff, circuit breaker |
| `internpilot/agents/supervisor.py` | Supervisor: scheduling, policy, controls |
| `internpilot/core/worker_pool.py` | Async worker pool: durable claims, per-domain limits, submit gate, memory-aware cap |
| `internpilot/core/lifecycle.py` | The 17-state lifecycle and its allowed transitions |
| `internpilot/browser/` | Shared Chromium, isolated contexts, saved sessions, keychain credentials |
| `internpilot/db.py`, `schema.py`, `migrations/` | SQLAlchemy Core data layer (SQLite or PostgreSQL), Alembic migrations, restart recovery |
| `internpilot/llm.py` | Claude client: model routing, exact-match cache, token and cost accounting |
| `internpilot/embeddings.py`, `rag/` | Local embeddings (fastembed) with a content-hash cache; prompt compression |
| `internpilot/cli.py`, `logjson.py` | `python -m internpilot` command line; structured, redacted logging |
| `internpilot/ats/forms.py` | Generic form engine: scans inputs, react-select menus, button toggles, radio/checkbox groups |
| `internpilot/sources/` | Job sources |
| `internpilot/security.py` | Prompt-injection defenses |
| `internpilot/dashboard/` | Dashboard API, session guard, live-event stream |
| `internpilot/events.py` | Typed live events, redaction, SSE dispatcher |
| `web/` | React dashboard (TypeScript, Vite, Tailwind, TanStack Query, Recharts) |
| `sim_portal/` | Simulated employer portals used by the tests and the demo |

## Install

Requires Python 3.11+ and, to build the dashboard, Node 20+.

```bash
git clone <this repo> && cd InternPilot
./run.sh demo        # synthetic profile + simulated portals; dashboard at http://127.0.0.1:8765
```

`run.sh` creates `.venv`, installs the Python packages and Chromium, copies `config.example.yaml` to
`config.yaml` (dry run), builds the dashboard when its sources changed, and then runs the command you give it
(default `start`). It does each step only when needed, so it is also the everyday launcher.
`./run.sh doctor` checks the setup.

Manual equivalent:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt            # requirements-dev.txt adds ruff, mypy, coverage, pip-audit
playwright install chromium
(cd web && npm ci && npm run build)        # dashboard bundle, served by the Python app
python -m internpilot start
```

## Dashboard

`start`, `demo` and `dashboard` serve it at http://127.0.0.1:8765 (localhost only by default).

Three sections, a batch indicator and a settings icon. Everything technical lives under Settings → Diagnostics.

| Section | What it does |
|---|---|
| **Explore** (home) | Every eligible internship in one compact table: company, position, location, match score, posting date and status. Search, filter (status, minimum match, platform), sort, and open a posting for its score breakdown. **Apply** acts on one posting, **Apply selected** queues exactly the checked ones, and **Apply all** queues every eligible posting you haven't applied to that matches the current filters, showing the count before you confirm. After that the agent works through the batch on its own. Submit happens only where automation is allowed and live mode is on. Duplicates, daily caps, eligibility and submit locks still apply. The header shows progress as *done / total* |
| **Needs Attention** | Only things a person has to do: sign in, a CAPTCHA or human check, questions only you can answer (attestations and sensitive disclosures flagged), unconfirmed submissions, and failures. Each item says what is needed and has one direct action: open the browser on that application, answer inline, retry, or say whether it was submitted. Resolving an item resumes that application while the others keep running. The count sits next to the nav label. With nothing waiting it reads "You're all caught up." |
| **Applications** | Every application, queued, in progress, filled, submitted or failed, with date, match and status. Opening one shows the confirmation or error, the application URL, the resume used, the cover letter, open questions, and **every field exactly as entered**, each tagged with where the answer came from (profile, saved answer, rule, or written by AI). *Filled, not submitted* (dry run) is never shown as *Submitted* |
| **Settings** | Minimum match, auto-apply score, target roles and locations, daily limit, browser concurrency, API budget and models, and the live-submission gate. Also: profile & resume, every other setting, and **Diagnostics** (live log, workers and resources, the 17-state pipeline, analytics) |

The agent menu in the header shows whether the agent is running and holds pause, resume and the emergency stop.
The interface is dark, compact and keyboard-friendly (`/` or ⌘K to search, `esc` to close a panel). It uses Geist.
The logo is in `docs/brand/`.

| | |
|---|---|
| ![Needs Attention](docs/screenshots/04-needs-attention.png) | ![Batch progress](docs/screenshots/03-batch.png) |
| ![Applications](docs/screenshots/05-applications.png) | ![Settings](docs/screenshots/07-settings.png) |

**Live updates.** The agent writes events and state transitions to the database, which stays the source of
truth. The dashboard tails both tables and pushes them to the browser over Server-Sent Events with resumable
ids. A reconnecting tab gets what it missed (from memory, or from the database after a restart). If it missed too
much, it is told to reload its data. Events only tell the page which data to refetch. With no tab open the
stream does no database work, and closing or refreshing the page never affects the agent.

**Security.** The server accepts only localhost host names. The page sets an HttpOnly, SameSite=Strict
session cookie. Every API call needs it, and every change also needs a custom header and a same-origin
`Origin`. Logs and events are redacted before they leave the server: emails, phone numbers, tokens, cookies,
secret URL parameters, and your own contact details and address. Every action goes through the same
lifecycle rules as the agent: a verified submission can't be re-queued, and an uncertain one can't be retried
until you say what happened.

Development: `python -m internpilot dashboard` in one terminal and `cd web && npm run dev` in another (Vite on :5173
proxies the API).

## Configure

1. `cp config.example.yaml config.yaml`. Add your boards and companies, targets and thresholds.
2. `cp profiles/example_profile.yaml data/profile.yaml`. Fill in **only true facts**. Leave unknown fields
   `null`: the agent asks you once and then remembers the answer.
3. Put your resume at `data/resume.pdf`.
4. `export ANTHROPIC_API_KEY=...`, or set `llm.provider: none` to run fully deterministically.
5. Optional, for portals that need an account:
   `./run.sh login https://portal.example.com` opens a browser where you sign in yourself, and the
   session is saved locally. `./run.sh set-credential portal.example.com` stores a login in your OS
   keychain.

`config.yaml`, `.env` and everything under `data/` (profile, resume, database, receipts, browser sessions)
are git-ignored.

### Database

SQLite (`data/internpilot.db`) by default. For PostgreSQL, set `db_path` in `config.yaml` to a URL, or
`INTERNPILOT_DATABASE_URL=postgresql+psycopg://user@host/internpilot`. The schema is migrated automatically on
start (Alembic, `internpilot/migrations/`); a database from an older version is upgraded in place. To move existing
data to PostgreSQL:

```bash
python scripts/copy_database.py data/internpilot.db postgresql+psycopg://user@host/internpilot
```

Every job carries a lifecycle state (DISCOVERED → … → VERIFIED, see `internpilot/core/lifecycle.py`). Each
status change is validated and recorded in `state_transitions`, and the job detail API returns that history.

## Run

`./run.sh <command>` and `python -m internpilot <command>` are the same thing (run.sh sets up first).

```bash
./run.sh                       # start: discover → score → apply, continuously, with the dashboard
./run.sh start --once          # one cycle, then exit        (--no-dashboard, --dry-run, --no-llm, --open)
./run.sh discover              # discover and score only; never applies
./run.sh status                # mode, heartbeat, dry-run flag, job counts
./run.sh pause | resume        # a running agent picks it up within ~2 s
./run.sh stop                  # emergency stop: in-flight applications abort before their next step
./run.sh shutdown              # ask the agent process to exit
./run.sh apply JOB_ID [--live] # fill one application (dry run unless --live)
./run.sh assist [JOB_ID]       # you finish a CAPTCHA/emailed code in a visible browser
```

Only one agent runs per data directory (an OS file lock, released even if the process is killed).
The first Ctrl+C or SIGTERM (`docker stop`) winds down cleanly: nothing new starts, and applications in flight stop
before their next step and go back to the queue. A second one exits at once; anything left half-done is
recovered on the next start, and a submission cut off after Submit is never retried without you.
On a laptop, `./run.sh start --keep-awake` stops the Mac from idle-sleeping while the agent runs.
The old `python main.py --autonomous` style still works.

**Resources.** On an M4 MacBook Air each browser worker costs about 120 MB and very little CPU (8 workers use
under 40% of one core). The agent never starts more workers than fit in free memory, keeping 1.5 GB in reserve.

**Logs.** The console shows readable lines (`--log-json` or `INTERNPILOT_LOG_FORMAT=json` for JSON);
`data/logs/internpilot.jsonl` always gets JSON lines, rotated at 5 MB × 3. Both pass through the same redactor as
the dashboard, and the agent's audit trail (what the dashboard log shows) is included.

### Going live

New installs start in **dry-run mode**: forms are filled and screenshotted but never submitted. Check a few
dry-run screenshots in the dashboard first. When you're satisfied, set both of these in `config.yaml`:

```yaml
application:
  auto_submit: true
  dry_run: false
```

## Safety model

- **No fabrication.** Fields are filled from the profile, from KB answers you verified, or from Claude
  writing *only* from a retrieved `<candidate>` block. Generated text is rejected if it contains URLs,
  emails or phone numbers that aren't yours, placeholders, or a refusal. If the facts aren't there,
  the question goes to you.
- **Sensitive questions are never guessed.** Demographics, disability and veteran status come straight
  from your profile; if a value is missing, the agent picks the decline option. Attestations,
  assessments, CAPTCHAs and logins pause the application for you.
- **Prompt-injection defense.** Job text is sanitized, suspicious instructions are redacted and flagged,
  and third-party text is always wrapped as untrusted data. The LLM never chooses actions: every
  navigation and submit decision is deterministic code.
- **Bounded.** There's a daily application cap, a daily LLM budget, retry limits, and an emergency stop.
- **Your data stays local.** Secrets come from environment variables or the OS keychain. Nothing personal
  is committed.
- **Terms of service.** Discovery uses the official public job-board APIs. The Runway reader is off by
  default; it reads your own logged-in session, so check Runway's terms before you enable it. The agent
  never bypasses CAPTCHAs or bot detection.

## Tests

```bash
pytest -q                                     # backend, simulated portals, live stream, browser end-to-end
(cd web && npm run typecheck && npm test)     # dashboard unit and component tests
INTERNPILOT_TEST_PG=postgresql+psycopg://user@host/postgres pytest -q   # the same suite on PostgreSQL
```

The backend suite (201 tests) plus 28 dashboard unit and component tests covers matching and eligibility, form filling, duplicates, verification, recovery,
persistence and migrations, the lifecycle state machine, policy limits, concurrency, and the dashboard: API
security, live stream, emergency stop during a run, and a browser test that drives a dry run end to end through Explore, Apply selected, Needs Attention, Applications and Settings.
Resilience tests kill or stop a real agent process mid-run and restart it, take the portal down or make it hang
mid-application, expire a portal session, and drop PostgreSQL connections under a running agent; they check that
nothing is submitted twice and nothing is left stuck. `scripts/soak.py` runs the whole system for an extended
period with simulated dashboard tabs and reports memory, handle and thread growth.
End-to-end Playwright tests run against simulated portals:

- Greenhouse-style, Lever-style, and a three-step wizard
- CAPTCHA, login wall, flaky 503, and expired posting
- A "modern" portal reproducing quirks found on live Greenhouse and Ashby forms: late-loading
  dropdowns, hidden file inputs, Yes/No button toggles, required-by-CSS labels, conditional fields,
  and cookie banners

CI runs everything on SQLite and on PostgreSQL 17, plus Ruff, Mypy, `pip-audit`, `npm audit`, and a Docker build
that runs the demo inside the container. Locally: `pip install -r requirements-dev.txt && ruff check . && mypy`.

## Docker

```bash
docker compose up                       # SQLite in ./data
docker compose --profile postgres up    # with a PostgreSQL container (set INTERNPILOT_DATABASE_URL to
                                        #  postgresql+psycopg://internpilot:internpilot@postgres/internpilot)
```

The image builds the dashboard in a Node stage, runs as a non-root user, has a health check, and runs
`python -m internpilot start`. `./data` and `config.yaml` are mounted from the host, never copied into the image.
Inside the container the dashboard listens on all interfaces; Compose publishes it on the host's loopback only.

## Performance and project history

`docs/FINAL_REPORT.md` compares the original and final versions on speed, throughput, memory, token use and API
cost, test coverage and reliability, with measured numbers only. `DEVELOPMENT_PROGRESS.md` records each phase, the
decisions (ADR log) and the raw measurements; the benchmark JSON is in `docs/benchmarks/`.

## License

MIT

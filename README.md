# InternPilot

An autonomous agent that finds internships, scores them against your verified profile, and fills out and
submits applications on the employers' own portals (Greenhouse, Lever, Ashby, SmartRecruiters, Workday).
It runs with **one command**, explains every decision, and stops to ask you whenever an answer is not
already on file.

```bash
python main.py --autonomous
```

![Overview](docs/screenshots/01-overview.png)

> Screenshots come from the built-in demo (`python main.py --demo`), which uses a synthetic profile and
> simulated employer portals. No real person or company data is shown.

## What it does

| Stage | How |
|---|---|
| **Discover** | Official public job-board APIs (Greenhouse, Lever, Ashby), JSON imports, and an opt-in reader for your own Runway session. Postings are de-duplicated across sources (normalized company, title and city) and marked expired when they disappear or return 404. |
| **Match** | A 0–100 score using your rubric: skills 30, projects/experience 25, education 20, interests 15, location 5, recency 5. Retrieval runs over profile chunks with local embeddings. Claude reviews borderline scores (adjustment bounded to ±10) and checks eligibility. Postings that fail a mandatory requirement are rejected outright: PhD/Master's only, new grad, graduation window, minimum GPA, active clearance, outside the US, wrong term, other-university only. |
| **Decide** | ≥ 80 auto-apply · 65–79 review queue · < 65 skip. All thresholds are configurable. |
| **Apply** | Playwright drives the real form. It fills the form from your profile and a growing knowledge base of answers you've verified, attaches your resume, and writes open-ended answers with Claude from verified facts only. It then confirms the submission and saves a screenshot and an HTML receipt. |
| **Recover** | Bounded retries with exponential backoff and jitter, a per-source circuit breaker, and saved browser sessions. On a CAPTCHA, login wall, unknown question or attestation it pauses that application, notifies you, and moves on to the next. |
| **Supervise** | Daily cap, minimum score, preferred and excluded companies, locations, search interval, LLM budget, auto-submit switch, dry run, pause/resume, and an emergency stop. |

![Job detail](docs/screenshots/02b-job-detail.png)

## Architecture

```mermaid
flowchart LR
    subgraph Sources
      GH[Greenhouse API]; LV[Lever API]; AB[Ashby API]; RW[Runway, opt-in]; JS[JSON import]
    end
    Sources --> D[Discovery Agent<br/>sanitize · dedupe · expire]
    D --> DB[(SQLite WAL / PostgreSQL)]
    P[Profile Agent<br/>verified facts · KB · retrieval] --> M
    DB --> M[Matching Agent<br/>rubric + Claude review]
    M --> S{Supervisor<br/>policy · caps · stop}
    S -->|≥ auto threshold| A[Application Agent<br/>Playwright state machine]
    S -->|review band| H[Dashboard: Needs you]
    A --> F[Form engine<br/>scan · decide · fill]
    F --> R[Response Agent<br/>grounded answers + validation]
    A --> V[Verification Agent<br/>confirmation · receipts]
    A --> E[Error Recovery<br/>retry · backoff · breaker]
    F -->|unknown / sensitive| H
    H -->|your answer → KB| P
    DB --> UI[FastAPI dashboard]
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
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
(cd web && npm ci && npm run build)   # dashboard bundle, served by the Python app
```

Try it with no setup at all, using synthetic data and simulated portals:

```bash
python main.py --demo            # dashboard at http://127.0.0.1:8765
```

## Dashboard

`--autonomous`, `--demo` and `--dashboard` serve it at http://127.0.0.1:8765 (localhost only by default).

| Page | What it shows |
|---|---|
| Overview | Discovered, eligible, verified, in progress, awaiting verification, failed; average score, applications per hour, average duration, API spend, cost per verified submission, uptime, daily activity |
| Internships | Every posting, searched, filtered, sorted and paged on the server, with matching and missing qualifications and the full score breakdown |
| Pipeline | The 17-state lifecycle with counts, the transitions between states, live transitions, and every application attempt: step reached, fields filled, open questions, retries, failure, evidence, generated answers, duration, API use |
| Action center | Sign-ins, CAPTCHAs, unanswered questions (attestations flagged), uncertain submissions, failures, scheduled retries. Acting here resumes the work without restarting the agent |
| Live monitor | Workers and their assignments, utilization, queue depth, per-domain concurrency, CPU, memory, browser processes, errors, retries, and the structured log as it happens |
| Analytics | Applications over time, by role, by company; score distribution; outcomes; completion times; API spend and tokens; cache hits; per platform; measured sequential vs concurrent throughput. Only recorded data, nothing estimated |
| Profile | Resume, skills, education, experience, projects, preferences, verified answers. Edits clear generated answers and re-score queued jobs. Identity, work authorization and demographic answers are read-only here |
| Settings | Mode, limits, workers, thresholds, models, schedule, targets; start, pause, resume, stop, emergency stop. Live submissions need the operating rules met and a typed confirmation |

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

Development: `python main.py --dashboard` in one terminal and `cd web && npm run dev` in another (Vite on :5173
proxies the API).

## Configure

1. `cp config.example.yaml config.yaml`. Add your boards and companies, targets and thresholds.
2. `cp profiles/example_profile.yaml data/profile.yaml`. Fill in **only true facts**. Leave unknown fields
   `null`: the agent asks you once and then remembers the answer.
3. Put your resume at `data/resume.pdf`.
4. `export ANTHROPIC_API_KEY=...`, or set `llm.provider: none` to run fully deterministically.
5. Optional, for portals that need an account:
   `python main.py --login https://portal.example.com` opens a browser where you sign in yourself, and the
   session is saved locally. `python main.py --set-credential portal.example.com` stores a login in your OS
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

```bash
python main.py --autonomous        # discover → score → apply, continuously, with the dashboard
python main.py --once              # one cycle, then exit
python main.py --apply JOB_ID      # fill one application as a dry run (screenshot, no submit)
python main.py --apply JOB_ID --live
python main.py --stop              # emergency stop (also a button in the dashboard)
```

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

The backend suite (167 tests) plus 22 dashboard unit tests covers matching and eligibility, form filling, duplicates, verification, recovery,
persistence and migrations, the lifecycle state machine, policy limits, concurrency, and the dashboard: API
security, live stream, emergency stop during a run, and a browser test that drives a dry run end to end.
End-to-end Playwright tests run against simulated portals:

- Greenhouse-style, Lever-style, and a three-step wizard
- CAPTCHA, login wall, flaky 503, and expired posting
- A "modern" portal reproducing quirks found on live Greenhouse and Ashby forms: late-loading
  dropdowns, hidden file inputs, Yes/No button toggles, required-by-CSS labels, conditional fields,
  and cookie banners

CI runs everything on SQLite and on PostgreSQL 17.

## Docker

```bash
docker build -t internpilot .
docker run --rm -p 127.0.0.1:8765:8765 -v "$PWD/data:/app/data" -v "$PWD/config.yaml:/app/config.yaml" \
  -e ANTHROPIC_API_KEY internpilot
```

The image builds the dashboard in a Node stage and runs `--autonomous`. Inside the container the dashboard
listens on all interfaces; publish it to the host's loopback only, as above.

## License

MIT

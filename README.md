# InternPilot

An autonomous agent that finds internships, scores them against your verified profile, and fills out and
submits applications on the employers' own portals (Greenhouse, Lever, Ashby, SmartRecruiters, Workday).
It runs with **one command**, explains every decision, and stops to ask you whenever an answer is not
already on file.

```bash
python main.py --autonomous
```

![Overview](docs/screenshots/overview.png)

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

![Job detail](docs/screenshots/job_detail.png)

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
| `internpilot/dashboard/` | Dashboard API and single-page UI |
| `sim_portal/` | Simulated employer portals used by the tests and the demo |

## Install

Requires Python 3.11+.

```bash
git clone <this repo> && cd InternPilot
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

Try it with no setup at all, using synthetic data and simulated portals:

```bash
python main.py --demo            # dashboard at http://127.0.0.1:8765
```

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
pytest -q
```

105 tests cover matching and eligibility, form filling, duplicates, verification, recovery, persistence,
policy limits and the dashboard API. They also run end-to-end Playwright tests against simulated portals:

- Greenhouse-style, Lever-style, and a three-step wizard
- CAPTCHA, login wall, flaky 503, and expired posting
- A "modern" portal reproducing quirks found on live Greenhouse and Ashby forms: late-loading
  dropdowns, hidden file inputs, Yes/No button toggles, required-by-CSS labels, conditional fields,
  and cookie banners

## Docker

```bash
docker build -t internpilot .
docker run --rm -p 8765:8765 -v "$PWD/data:/app/data" -v "$PWD/config.yaml:/app/config.yaml" \
  -e ANTHROPIC_API_KEY internpilot
```

The image runs `--autonomous` with the dashboard bound to `0.0.0.0` inside the container.

## License

MIT

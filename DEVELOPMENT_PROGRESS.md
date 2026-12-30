# InternPilot: development progress

This file lets any session resume the architectural migration accurately. Update it at the end of every phase.

## Ground rules (from the spec)
- Incremental migration: preserve form-filling logic, selectors, portal integrations and every fixed bug.
- Each stage: tests → regression → benchmark → security review → commit + push.
- **Real submissions stay off** (`dry_run: true` in the local `config.yaml`) until dry-run testing on the new
  architecture passes **and** the user has set the autonomous operating rules. Live mode was paused on
  2026-12-04 for the migration; it had been enabled on 2026-12-02, and two applications were confirmed then.
- Never commit personal data: `config.yaml`, `.env`, and everything under `data/` stay git-ignored.
- **Quality gate (from Phase 4 on):** a phase is complete only when GitHub Actions CI is green on both the
  SQLite and the PostgreSQL job for the phase's commit. A successful push is not enough. `phase3` marks the
  original Phase 3 commit; `phase3-validated` marks the first commit with green CI (the xvfb fix).

## Status

| Phase | State | Commit |
|---|---|---|
| 0. Audit and baselines | done | `phase0` tag |
| 1. Async browser workers, durable queue, idempotent submit | done | `phase1` tag |
| 2. Embeddings, caching, model routing | done | `phase2` tag |
| 3. SQLAlchemy, migrations, lifecycle state machine | done | `phase3` tag |
| 4. React dashboard with live events | done | `phase4` tag |
| 5. Ruff, Mypy, structured logging, CLI, Compose, CI | done | `phase5` tag (CI run 47433742397, all 4 jobs green) |
| 6. Profiling, optimization, resilience | done | `phase6` tag (CI run 47446385011, all 4 jobs green) |
| 7. Final validation and docs | done | `phase7` tag (CI run 47455465212, all 4 jobs green) |
| Frontend redesign | done | `redesign` tag (CI run 47470683635, all 4 jobs green) |
| Audit, repair, Chrome extension, launchd service | done | `extension` tag (CI run 47481446413, all 4 jobs green) |
| Outreach | built; written drafts untested live (Anthropic credit ran out), template path tested on real data | `02f705c` (CI run 47684656995, all 4 jobs green) |
| Recruiter discovery and side panel Outreach | researched and verified on 7 real companies; drafts written live; nothing sent | `950804d`, `8bf69e8`, `e49bf9d` (CI run 47949967160, all 4 jobs green) |
| Application obstacles | simulated portals; not yet tried on a real portal | `6010d16`, `d4d5a73` (CI run 48375222034, all 4 jobs green) |
| Auto Submit | simulated portals; first real submission confirmed on Greenhouse (guided window) | `ccdb4f3` (CI run 47608602511, all 4 jobs green) |

## Phase 0 audit (2026-12-04)

### What works and must be preserved
- `internpilot/ats/forms.py`: the scanner (`SCAN_JS`) and filler. Handles react-select comboboxes with
  scoped options, hidden file inputs, `requiredInput` shadows, Yes/No button pairs, CSS-required labels,
  conditional rescans, and employment/education sections. These were found and fixed on live Greenhouse,
  Lever and Ashby forms.
- `internpilot/agents/profile.py`: deterministic answers, KB reuse, and `choose_option` guards (a yes/no
  answer never maps onto non-yes/no options; numeric options get no fuzzy matching).
- `internpilot/agents/verification.py`: confirmation detection, CAPTCHA and emailed-code detection.
- `internpilot/agents/matching.py`: rubric and eligibility rules. Includes graduate-only, graduation-date,
  term, co-op, non-US (real state codes only) and the one-application-per-role merge.
- `internpilot/security.py`: sanitizing untrusted text and wrapping it as `<job_posting>` and similar tags.
- Assist mode (`--assist`): a headed browser where the agent clicks Submit and the human completes
  verification.
- The simulated portals (`sim_portal/`) reproduce every real-world quirk found so far.

### Architectural weaknesses found
1. **No idempotency across a crash.** A job interrupted after the Submit click stays `applying`, and nothing
   records whether the submit happened. On restart a person has to guess. *Fix in Phase 1: write-ahead
   submit intent; any uncertain submit blocks automatic resubmission.*
2. **Sequential and synchronous.** One application at a time on Playwright's synchronous API; CPU sits at
   about 13% while waiting on I/O.
3. **The LLM always uses Opus.** There is no routing, and no exact or semantic answer cache beyond the KB.
4. **Hashing embeddings.** Fast, but only lexical; a semantic model should rank better.
5. **Raw sqlite3** with no migrations, no state-transition history, and no foreign keys.
6. **Single-file HTML dashboard** that polls instead of streaming.
7. No linting or type checking, no Compose, and unstructured logs.

## Baseline measurements (Phase 0, before any migration)

`scripts/benchmark.py --label baseline-sequential --jobs 24 --latency-ms 300` ran on Darwin arm64
(10 CPUs) with Python 3.13, against the simulated portals. Synthetic data, FakeLLM.
Full output: `docs/benchmarks/baseline-sequential.json`.

| Metric | Baseline |
|---|---|
| Applications (24 postings across 4 portal types) | 18 submitted to the simulated portal, 6 needs_input (the designed attestation) |
| Apply stage wall time | **207.1 s** |
| Mean / p50 / max application latency | 8.57 / 6.19 / 16.91 s |
| Throughput | 417 applications/hour |
| CPU time during the apply stage | 17.3 s (about 8% utilization) |
| Peak / mean RSS (Python + Chromium) | 542 / 465 MB |
| Matching throughput (deterministic, no LLM) | 546 postings/s |
| Test suite | 93 passed, 146 s |

Real LLM usage to date, from the local database (aggregates only):

| Purpose | Calls | Input tokens | Output tokens | Cost |
|---|---|---|---|---|
| matching review | 20 | 74,080 | 3,801 | $0.37 |
| written responses | 56 | 152,854 | 41,561 | $1.44 |
| **total** | 76 | | | **$1.82** |

All calls went to `claude-opus-5-5`. A matching review averaged 3,704 input tokens, and a response 2,730.

## Phase 1 results (2026-12-04)

What changed:
- `internpilot/browser/manager.py`: `AsyncBrowserManager`. One Chromium per batch, an isolated context
  per application, atomic owner-only (0600) storage-state writes, and a relaunch if Chromium dies.
- `internpilot/ats/forms.py`, `agents/application.py`, `agents/verification.py`: converted to the async
  API with the same logic. LLM calls run in `asyncio.to_thread`, so they never block other workers.
  `VerificationAgent.judge` is now a pure function with its own unit tests.
- `internpilot/core/worker_pool.py`:
  - bounded queue (backpressure)
  - atomic DB claim (`queued_auto → applying`)
  - per-domain semaphores
  - daily-cap slot reservation for in-flight live jobs
  - a global Submit gate for `min_seconds_between`
  - per-worker crash isolation and utilization stats
- Idempotency: the `submit_intents` table holds a write-ahead record of every live Submit click. An intent
  ends `confirmed`, `not_submitted` or `uncertain`. Uncertain moves the job to `submit_uncertain` and
  blocks resubmission of that role (also across mirrors, by dedupe key and apply URL) until the user picks
  "It was submitted" or "Not submitted, retry" in the dashboard.
- Restart recovery (`Database.recover_interrupted`) runs before every batch:
  - a pending intent becomes uncertain
  - a job left in `applying` with no intent is requeued
  - an orphaned `running` application is closed
- **Real-portal bug found and fixed during regression testing.** Ashby re-renders the form after parsing
  the uploaded resume, which wiped the scanner's `data-ip-id` tags, so every later field timed out after
  30 s. On a live Ashby posting (nooks) it was 277 s and 11 questions wrongly sent to the user. That was
  identical on the pre-migration code, so the bug predates the migration. Now files go first, and each
  field is relocated by (kind, label) when its tag is gone. The same posting takes **10.9 s**, and only
  the SMS-consent checkbox (the user's call) is left. The simulated `modern` portal reproduces the
  re-render, and the test fails without the fix.
- Location pickers get alternate spellings consistent with the answer ("Atlanta, Georgia, United States").

### Benchmarks (24 simulated applications, 300 ms portal latency, same machine as the baseline)

| Config | Wall time | Throughput | p50 latency | Peak RSS | Mean RSS |
|---|---|---|---|---|---|
| Baseline (sync, phase0) | 207.1 s | 417/h | 6.19 s | 542 MB | 465 MB |
| Async, 1 worker | 206.5 s | 418/h | 6.13 s | 556 MB | 479 MB |
| Async, 4 workers | 57.9 s (**3.6×**) | 1,491/h | 6.17 s | 913 MB | 735 MB |
| Async, 8 workers | 35.3 s (**5.9×**) | 2,451/h | 6.23 s | 1,420 MB | 997 MB |

Per-application latency is unchanged, so the speedup is pure concurrency. Memory grows by roughly
90–110 MB per worker (one renderer per context). The live default stays at **3 workers and 2 per domain**:
real portals deserve politeness, and the daily cap (25) is the actual limit on live throughput.
The CPU-time figures in the JSON undercount, because Chromium renderers exit before they're sampled; to be
fixed in Phase 6.

### Real-portal dry runs (copy of the real DB, LLM off, never submitted)

| ATS | Posting | Result |
|---|---|---|
| Greenhouse | Muon Space | dry_run_ok, 17 fields, 13.6 s |
| Ashby | nooks | 14 fields, 10.9 s; asks only the SMS-consent question |
| Lever | Palantir | 20 fields; asks the same Palantir-specific questions as before (languages, offer deadlines…) |

Tests: **105 passed**. That's 12 new in `tests/test_workers.py`, plus the re-render quirk in the modern
portal.

## Phase 2 results (2026-12-04)

### Token use: prompt compression, measured with the free token-counting endpoint on 40 real postings
`scripts/measure_prompts.py`, exact counts, no generation.

| Prompt | Before | After | Change |
|---|---|---|---|
| Matching eligibility review | 3,250 tokens (mean) | 1,682 | **−48%** |
| Open-ended written answer | 2,887 tokens (mean) | 1,793 | **−38%** |

`internpilot/rag/compress.py` is deterministic:
- The review sees the posting's requirement lines, with EEO, compensation and benefits boilerplate dropped.
- A written answer sees the posting's opening plus the sentences most similar to the question.
- Both retrieve 5–6 profile chunks instead of 8.

### Model routing: quality checked before switching
`scripts/eval_review_routing.py` ran on 16 real postings, 6 of them known-ineligible from verified posting
text, with live API calls.

| Arm | Accuracy vs labels | Ineligible caught | Cost per review | Latency |
|---|---|---|---|---|
| Opus 5.5, full prompt (previous behavior) | 12/16 | 5/6 | $0.02001 | 3.2 s |
| Opus 5.5, compressed | 13/16 | 6/6 | $0.01207 | 2.6 s |
| **Haiku 5.5, compressed** | 13/16 | 6/6 | **$0.00039** | 2.2 s |

The three "misses" against the labels were labeling errors: Dandy requires an MS ("Currently pursuing an MS
degree"), and two Palantir postings require "planning on graduating in 2028". Against the posting text,
Haiku with compression was right on 16/16. The eligibility review now routes to `claude-haiku-5-5`, which is
**51× cheaper per review than the previous behavior**. Personalized written answers stay on
`claude-opus-5-5`. The two missed phrasings became free deterministic rules, and the rule recheck then
removed every Palantir posting except one, which saved the user eight pointless questions.

### Caching
- **Exact-match LLM cache** (`llm_cache`): an identical model, purpose, prompt and schema costs $0.
- **Semantic answer cache** (`answer_cache`): generated answers to questions about the candidate are reused
  across companies when question similarity is ≥ 0.90. Company- or role-specific questions are reused only for
  the same company and role.
- **Embedding cache** (`embeddings`, keyed by content hash): re-embedding 110 postings took 35.8 s cold and
  0.04 s warm.
- Cache hits are recorded in `llm_usage` (`cached=1`). `usage_summary()` reports the hit rate, cost by model,
  cost by purpose, and cost per submitted application. Every call is attributed to its job and process
  session (`CURRENT_JOB` contextvar, `SESSION_ID`).

### Stage 2 semantic matching: accuracy measured on 110 hand-labeled real postings
Labels (2 core / 1 adjacent / 0 off-target) are kept locally in `data/eval/` and never committed.
`scripts/eval_matching.py`:

| Signal | AUC (core vs off) | AUC (any fit vs off) | NDCG |
|---|---|---|---|
| hashing similarity, title+description | 0.701 | 0.647 | 0.906 |
| bge-small similarity, description only | 0.620 | 0.620 | 0.819 |
| bge-small similarity, title+description | 0.779 | 0.736 | 0.903 |
| **Full rubric, hashing experience component (previous)** | 0.906 | 0.856 | 0.967 |
| **Full rubric, semantic experience component (new default)** | **0.925** | **0.878** | **0.969** |

This is a modest but consistent gain on a small set. Semantic is the default (`matching.embedder: auto`)
when fastembed is installed, and hashing is the fallback. Calibration maps p10–p90 of the signal over
the user's own postings, with no labels, and is cached in `state`.

### Embedding footprint and throughput
- fastembed (ONNX Runtime) adds **+170 MB** to the venv instead of PyTorch's ~1 GB+. Model 64 MB.
- The model adds +342 MB RSS while loaded, so it is released after every scoring pass and reloads from disk
  in about 1–2 s.
- Matching throughput (`phase2-matching-*.json`, 1,000 postings):
  - hashing: 506–990 postings/s across runs (noisy machine; baseline 546)
  - semantic: 33.5/s cold (model inference), 692/s warm (cached)
  - peak RSS while scoring: 86 MB with hashing, 376 MB with semantic
- The NumPy port of the hashing embedder is numerically identical to the old one (max diff 3e-8) and
  about 2.2× faster on warm caches, thanks to cached feature hashes.

### Thresholds (spec defaults)
85+ priority, 75–84 auto-apply, 60–74 review, <60 skip. The LLM review band is now 55–100, because it is
cheap. The local `config.yaml` was updated the same way. Live submission is still off.

Tests: **116 passed** (+11: `tests/test_llm_layer.py`, the semantic-stage test, new eligibility phrasings).

## Phase 3 results (2026-12-04)

### What changed
- **SQLAlchemy Core** (`internpilot/schema.py`) is now the single definition of the schema. `internpilot/db.py`
  keeps every public method signature, so nothing above it changed. Every SQLite-only construct is gone:
  - `INSERT OR REPLACE` became dialect `ON CONFLICT`
  - `?` strings became Core expressions
  - `PRAGMA table_info` migrations moved to Alembic
  - `sqlite3.Row` became plain dicts

  SQLite still runs in WAL mode on one shared connection behind a lock, which is the same concurrency model as
  before. PostgreSQL uses a connection pool. A path means SQLite; a URL (or `INTERNPILOT_DATABASE_URL`) means
  PostgreSQL.
- **Alembic** (`internpilot/migrations/`) runs in-process whenever a database is opened. If the database is
  already at head, opening it is just one version check.
  - `0001_baseline` adopts a pre-Alembic database in place. It creates only the tables, columns and indexes
    that are missing, and copies or rewrites no rows.
  - `0002_lifecycle` adds three things:
    - `jobs.lifecycle`, `jobs.retry_count`, `jobs.next_attempt_at`
    - `applications.checkpoint`
    - the `state_transitions` table

    It backfills the lifecycle from each existing status.
- **Lifecycle state machine** (`internpilot/core/lifecycle.py`) covers all 17 spec states, derived from
  `JobStatus` plus checkpoints inside an attempt:
  - IN_PROGRESS → FORM_ANALYSIS → FORM_COMPLETION → READY_TO_SUBMIT.

  Every status change is validated inside the transaction that writes it and persisted with its actor and
  reason. Scoring records NORMALIZED → SCORED → QUEUED / REVIEW_REQUIRED / SKIPPED.

  Rules:
  - Outcomes (SUBMITTED, SUBMIT_UNCERTAIN, DRY_RUN_OK, NEEDS_*, RETRY_SCHEDULED, FAILED) come only from
    APPLYING.
  - The system can never leave SUBMITTED or SUBMIT_UNCERTAIN.
  - Only the user can resolve an uncertain submit.
  - The dashboard returns 409 for illegal user actions.
- **RETRY_SCHEDULED and a dead letter.** A transient failure (timeout, 5xx, browser crash) is retried with
  exponential backoff: 15, 30, 60 minutes, capped at 6 h. After `max_retries` (3) the job goes to FAILED and
  waits for a person. A permanent failure goes straight to FAILED. The supervisor requeues due retries at the
  start of each apply pass.
- `GET /api/jobs/{id}` returns the transition history; `/api/stats` returns counts per lifecycle state.
- `scripts/copy_database.py` copies any database to another (e.g. SQLite → PostgreSQL):
  - brings both ends to head first
  - refuses a non-empty target
  - resets PostgreSQL sequences
  - verifies per-table counts

### Bug found by the state machine
Re-running the worker pool (or `apply()`) over a job that was already submitted relabelled it from
`submitted` to `duplicate`. No duplicate submission was possible, since the intent check blocked it, but the
record of a real submission was overwritten. Both paths now leave submitted and in-doubt jobs untouched, and
a regression assertion was added.

### Verification
- Tests: **SQLite 144 passed. PostgreSQL 17: 143 passed, 1 skipped** (the model-download test, skipped by flag
  as in CI). It is the full suite, not a subset. The PostgreSQL run used a throwaway local cluster
  (initdb + pg_ctl in the scratch dir, TCP only) with a fresh database per test. CI now has a `postgres` job
  that does the same with a service container.
- +28 tests in `tests/test_lifecycle.py`:
  - the transition rules
  - persisted paths
  - checkpoints
  - backoff and the dead letter
  - the dashboard 409
  - adopting a pre-Phase-2 database
  - migrations matching `schema.py` exactly
  - copy and sequence continuation on both backends
- **Real database migrated in place.** A backup was taken first, to the git-ignored
  `data/backups/internpilot-pre-phase3-20261204-095841.db`. All 11 tables kept identical row counts
  (358 jobs, 38 applications, 439 events, 791 embeddings …) and `PRAGMA integrity_check` returned ok.
- **Parity on real data.** A copy of the real database was copied into PostgreSQL. These gave identical
  results on both backends:
  - job counts, lifecycle counts
  - the four list orderings
  - the review-queue filter
  - applications, open questions
  - usage summary, KB, events, embeddings

  The company A–Z sort first differed, because of PostgreSQL's locale collation. It is now case-insensitive
  in byte order on both. The PostgreSQL copy was dropped afterwards.
- **Real-portal dry run** on a copy of the migrated database (LLM off, never submitted): a Greenhouse posting
  from the review queue gave `dry_run_ok` with 17 fields filled and 0 open questions. The recorded path was
  REVIEW_REQUIRED → IN_PROGRESS → FORM_ANALYSIS → FORM_COMPLETION → READY_TO_SUBMIT.

### Cost of the new data layer (SQLite, 500 jobs with 3 KB descriptions, median of 3 runs, same machine)
| Operation | Phase 2 (sqlite3) | Phase 3 (SQLAlchemy) |
|---|---|---|
| create empty DB (incl. migrations) | 4.3 ms | 20.0 ms |
| reopen existing DB | 0.55 ms | 1.5 ms |
| `save_job`, insert | 0.11 ms | 0.27 ms |
| `save_job`, status change | 0.09 ms | 0.29 ms |
| `list_jobs` (500 rows) | 11.3 ms | 14.3 ms |
| `get_job` | 0.023 ms | 0.13 ms |
| `log` | 0.056 ms | 0.072 ms |

A status change now validates the transition and writes its history row in the same transaction, so it is
three statements instead of one. The first version cost 0.93 ms per `save_job`, because statements were
built from literal values and SQLAlchemy re-hashed every value, 3 KB descriptions included. Statements are
now built once and executed with bound parameters. Every figure is sub-millisecond, against 10–60 s per
application. `get_job` / `list_jobs` statement caching is left for Phase 6.

## Phase 4 results (2026-12-04)

### What changed
- **React dashboard** (`web/`): React 19, TypeScript (strict, `noUncheckedIndexedAccess`), Vite 8, Tailwind 4,
  TanStack Query 5 and Virtual, Recharts 3. Eight lazily loaded pages: Overview, Internships, Pipeline,
  Action center, Live monitor, Analytics, Profile, Settings. Built into `internpilot/dashboard/static/dist`
  (git-ignored; CI and the Docker image build it) and served by the existing FastAPI app. The old single-file
  HTML page is gone; if the bundle hasn't been built, a fallback page says how to build it.
- **Live events** (`internpilot/events.py`): typed Pydantic event schemas: log, transition, metrics, hello.
  `scripts/gen_ts_types.py` generates the TypeScript types, and CI fails if they drift. An `EventDispatcher`
  tails the `events` and `state_transitions` tables and sends Server-Sent Events. Details:
  - The cursor is composite (`<event id>.<transition id>`), so a client resumes exactly where it left off.
  - When the agent writes in-process, a database commit wakes the dispatcher at once. Otherwise it polls
    every second, and only while a tab is open.
  - A 50-id overlap window plus a seen-set covers PostgreSQL commits that land out of id order.
  - Replay comes from a 2,000-frame buffer, or from the database (up to 1,000 events). A client further
    behind gets `gap` and refetches everything.
  - Each client has a bounded queue (500). A client that falls behind is cut off and reconnects with its
    `Last-Event-ID`.
  - Events only invalidate cached queries (debounced 800 ms). The database stays authoritative.
- **API** (`internpilot/dashboard/{app,queries,manage,metrics,security}.py`): server-side paged, filtered and
  sorted explorer (sort keys whitelisted, max 200 rows); score explanation; pipeline counts and transition
  edges; per-application detail; action center; monitor; cached analytics; guarded config and profile edits;
  resume upload. Migration `0003_dashboard_indexes` adds nine indexes for these queries.
- **Controls without restarts.** Dashboard Stop and Emergency stop idle the agent instead of exiting, so the
  dashboard keeps working. Only `main.py --stop` exits. Emergency stop sets `halt_inflight`: an in-flight
  application aborts at its next form step or just before Submit and goes back to the queue. It never aborts
  between the Submit click and verification. Answering a job's last question, or resolving an uncertain
  submission, sets `apply_now`, and the running agent applies right away. Config and profile edits are
  reloaded in place at the next cycle (`Container.refresh_if_changed`). A CLI `--dry-run` or `--no-llm`
  survives these reloads (`Settings.forced`).
- **Live-submission gate.** Turning live submissions on from the dashboard needs the typed phrase
  `ENABLE LIVE SUBMISSIONS`, at least one successful dry run in the last 14 days, a daily limit of 1–50, a
  daily API budget, and an auto-apply threshold of at least 60. A CLI `--dry-run` can't be overridden. It
  was not switched on: the local `config.yaml` still has `dry_run: true`.
- **Profile edits** can change skills, interests, summary, education, experience, projects and preferences.
  Identity, work authorization and EEO answers stay read-only (they are attestations). A save is validated
  against the same model the agent loads and backed up. It clears generated answers and cached
  matching/response LLM results, and re-scores queued, review, skipped and rejected jobs.

### Security
- **Localhost only.** The server binds to 127.0.0.1 by default. A Host allow-list stops DNS rebinding.
- **Session cookie.** It is HttpOnly and SameSite=Strict, holding a random secret from
  `data/.dashboard_secret` (mode 0600). Every `/api` and `/receipts` path requires it, except `/api/health`.
- **Changes.** Every mutating request also needs the `X-InternPilot` header and a same-origin `Origin`.
- **Headers.** CSP, `frame-ancestors 'none'`, nosniff and no-referrer.
- **Redaction.** Events, logs and errors are redacted before they leave the server: emails, phone numbers,
  bearer tokens, `token=`/`cookie=`/`password=` values, secret URL parameters, long tokens, sensitive dict
  keys, and the candidate's own email, phone, street and zip.
- **No privileged endpoints.** There is no endpoint that runs code, exposes the browser session file, or
  returns credentials.
- **Lifecycle rules apply to the UI.** Every action is validated by the same lifecycle rules as the agent,
  and the server answers 409 when one is refused. A verified submission can't be re-queued. An uncertain one
  can't be approved or retried until the user says whether it went through.

### Bugs found by the Phase 4 tests (all fixed)
- **Stream sort crash.** The dispatcher sorted merged events with the wrong tuple index. Every poll that
  found new log events raised, and the dispatcher's error handler hid it: no live log event was ever
  delivered. Found by the first real-server SSE test. Errors are now logged and counted in `stats["errors"]`.
- **Missed events after a disconnect.** With no tab open, the dispatcher moved its cursor forward but kept
  its replay buffer. A tab reconnecting after events happened while it was closed was told "resumed" and
  silently missed them. Now the first subscriber after an idle spell re-syncs and drops the stale buffer, and
  the idle dispatcher does no database reads at all.
- **Redaction over-match.** `token=…` swallowed the rest of a URL. And the phone pattern masked Unix
  timestamps such as `1796400216.53`.

### Verification
- **Backend tests.** Full suite, final code: **167 passed, 1 skipped** on SQLite (308 s) and **167 passed, 1
  skipped** on PostgreSQL 17 (338 s). Phase 3 had 142. New modules:
  - `test_dashboard_api.py` (14): session, CSRF and host protection; explorer paging, sort and filters;
    score explanation; invalid actions get 409; uncertain-submission handling; answering resumes an
    application; the live gate; config validation; profile invalidation; resume upload validation;
    redaction; no fabricated ratios.
  - `test_stream.py` (9), against a real uvicorn server: live log, transition and metrics events; redaction
    on the wire; reconnect replaying events written while disconnected; reconnect across a dashboard
    restart; gap detection; slow-client cut-off.
  - In the same module: 3 workers × 10 jobs while tabs connect and disconnect (no double submissions, worker
    snapshot visible, limits respected), and emergency stop during a 2-worker run (at most one application
    per worker finishes after the stop, every portal submission is verified in the database, none uncertain,
    none stuck applying, the rest back in the queue).
- **Frontend tests.** 22 Vitest tests:
  - LiveStore: connect, resume with Last-Event-ID, backoff 1→15 s, offline vs reconnecting, gap and
    fresh resync, bounded log buffer, stale detection, clean stop.
  - Debouncer coalescing.
  - Formatting: missing values render as "—", never 0.
  - Components: status badges always pair a glyph with a label; the lifecycle map shows 17 states; the table
    is virtualized (1,000 rows give fewer than 50 DOM rows); actions send the CSRF header and show a 409.
- **Browser end-to-end** (`test_dashboard_e2e.py`, Playwright, against the production bundle). A real
  `run_forever` agent starts paused. The test resumes it from the dashboard and reloads mid-cycle. Results
  then arrive over the stream without any reload: 12 discovered, dry runs OK, 0 verified submissions. It then:
  - answers the open attestation question in the action center (that application resumes and finishes as
    dry_run_ok);
  - searches and opens the score breakdown;
  - opens the pipeline (17 states) and an application's detail, then the monitor log, analytics charts and
    the profile;
  - checks the live gate refuses a wrong phrase;
  - presses emergency stop, then closes the browser.

  The agent thread is still alive and stopped. There are no console errors.
- **Real database compatibility.** A backup-API copy of the real `data/internpilot.db` migrated 0002 → 0003.
  Every dashboard endpoint returned 200 in 3–13 ms on 358 jobs and 38 attempts. The candidate's own email
  appears nowhere in `/api/events`. The real database itself was not modified.
- **Production build.** `tsc` is clean and Vite builds in about 0.2 s. Each page is its own 3.7–9.3 KB chunk
  (gzipped 1.3–3.1 KB). The shared app chunk is 316 KB (100 KB gzipped). Recharts is 436 KB (123 KB gzipped)
  and loads with the first page that draws a chart.
- **Screenshots** in `docs/screenshots/`: synthetic example profile, captured by the e2e test with
  `INTERNPILOT_SCREENSHOTS=docs/screenshots`.

### Dashboard overhead
Measured by `scripts/bench_dashboard.py` on 5,000 seeded jobs, with the dashboard in its own process. JSON is
in `docs/benchmarks/phase4-dashboard-{sqlite,postgres}.json`. Same laptop as the earlier phases (10 cores),
in desktop use.

| | SQLite | PostgreSQL 17 |
|---|---|---|
| Idle, no tab open: CPU / DB queries | 0.4–0.5% / **0 per s** | 0.4–0.5% / **0 per s** |
| Idle, 1 or 5 tabs: CPU / DB queries / stream | 0.9–1.0% / 5 per s / 196 B/s per tab | 0.9–1.0% / 5 per s / 196 B/s per tab |
| Agent writing 25 events/s, 5 tabs: CPU / queries | 1.2% / 5 per s | 1.3–1.4% / 5 per s |
| … stream per tab | 4.9–5.4 KB/s | 5.0–5.4 KB/s |
| … delivered | 100% to every tab | 100% to every tab |
| … event latency p50 / p95 (writer in another process) | 0.50 / 0.96 s | 0.51 / 0.97 s |
| Dashboard RSS | 49–99 MB | 52–105 MB |

Database queries don't grow with the number of tabs: one dispatcher serves all of them. The 0.5 s median
latency is the 1 s poll that applies when the agent is a separate process. In-process writes wake the
dispatcher immediately. RSS varies between runs because of macOS memory compression.

API latency on 5,000 jobs, p50 in ms. Ranges span repeated runs; the higher PostgreSQL figures came from a run
at load average 7.7 while the desktop was busy.

| Endpoint | SQLite | PostgreSQL |
|---|---|---|
| overview | 6.5–7.6 | 12–31 |
| explorer, first 100 | 8–10 | 12–34 |
| explorer, search | 12–18 | 16–38 |
| explorer, sort by company, offset 4,000 | 17–18 | 17–34 |
| pipeline | 7–9 | 5–12 |
| action center | 21–24 | 44–160 |
| monitor | 1.9 (17.7 before the fix below) | 4.5–14 (42 before) |
| analytics: cold / cached | 55–66 / 1.3 | 59–206 / 1.7–6 |

The monitor endpoint used to compute the whole action-center payload to get the retry list. It now has its
own query. The action center still loads each blocked job's latest application one at a time (N+1); that is
on the Phase 6 list.

### Limitations
- **Event delay.** Live events from an agent in another process arrive within about 1 s. An in-process
  agent is immediate.
- **History.** The pipeline's transition history starts at Phase 3; earlier changes were never recorded.
  On the real database there are no transition rows yet.
- **Monitor accuracy.** When the dashboard runs inside the agent process (`--autonomous`), the monitor
  says so instead of showing the same CPU and memory twice. CPU covers the agent process; Chromium is
  shown separately.
- **Redaction errs on the side of privacy.** A bare 10-digit number is masked as a phone number even when it
  isn't one.
- **Docker.** The multi-stage Dockerfile has not been built locally (no Docker on this machine). CI builds
  the bundle natively.
- **Mobile.** The dashboard is built for a desktop browser; there is no mobile layout.

## Phase 5 results (2026-12-04)

### What changed
- **One command.** `./run.sh` creates `.venv`, installs packages and Chromium (only when `requirements.txt`
  changed), copies the example config (dry run), builds the dashboard when its sources are newer than the
  bundle, then runs `python -m internpilot start`: agent plus dashboard.
- **CLI** (`internpilot/cli.py`, `python -m internpilot`): `start`/`run` (`--once`, `--no-dashboard`, `--open`,
  `--skip-build`), `discover`, `dashboard`, `status`, `pause`, `resume`, `stop` (emergency stop: the process
  stays up), `shutdown` (the process exits), `doctor`, `demo`, `apply`, `assist`, `login`, `set-credential`,
  `import-json`, `recheck`. The old `main.py --flag` style is translated onto subcommands; `main.py` is now a
  shim.
- **Single instance.** `start` takes an `fcntl.flock` on `data/agent.lock`. The OS releases it if the process
  dies, so a crash never leaves a stale lock (tested with SIGKILL).
- **SIGTERM** unwinds like Ctrl+C (browser closed, log line written), so `docker stop` is clean.
- **Structured logging** (`internpilot/logjson.py`): readable console lines, or JSON with `--log-json` /
  `INTERNPILOT_LOG_FORMAT=json`; `data/logs/internpilot.jsonl` always JSON, rotating 5 MB × 3. Everything passes
  through the dashboard's Redactor, including the candidate's own contact details once the profile loads.
  `Database.log` (the audit trail) is also emitted on the `internpilot.audit` logger.
- **Ruff** (`pyproject.toml`: E, F, W, I, B, UP; line length 120) and **Mypy** (whole package; strict
  `disallow_untyped_defs` on `events`, `cli`, `logjson`, `core.lifecycle`, `dashboard.metrics`, `dashboard.security`).
  Narrow, commented overrides cover stub limitations (SQLAlchemy `Table()` overloads, Optional row values, the
  Anthropic SDK's TypedDicts, Alembic revisions). The formatter is not enforced: reformatting 56 working files
  only for style would violate "do not rewrite working functionality purely to conform".
- **Docker.** Non-root user, `HEALTHCHECK` on `/api/health`, shared Playwright browser path,
  `CMD python -m internpilot start`. `docker-compose.yml`: the app (loopback-only port, `init: true`, 60 s stop
  grace, 1 GB shm for Chromium, 3 GB memory cap), plus an optional `postgres` profile.
- **CI:** new `lint` job (Ruff, Mypy, `pip-audit`, `npm audit --audit-level=high`) and `docker` job (build,
  check the user is non-root, `doctor`, the demo end to end inside the container, `docker compose config`).
  The SQLite job now reports line coverage.

### Bugs found by the new checks (all fixed)
- **`main.py --demo` crashed** with `UnboundLocalError: build` (Ruff F823): the `--recheck` branch had a
  function-local `from internpilot.container import build`, which made `build` local to all of `main()`.
  Regression test: `test_legacy_demo_runs`.
- **Loop-variable capture (B023)** in the discovery retry callback and two scripts: harmless today (called
  synchronously) but fragile; now bound explicitly.
- **`zip()` without `strict=` (B905):** the five production sites that must be equal length now use
  `strict=True`, so a length mismatch raises instead of silently truncating.
- **Mypy:** the `Embedder` protocol lacked `release()`, which the matcher calls (the hashing embedder never
  reached that path); added to the protocol and as a no-op. Double regex searches replaced with walrus
  bindings; `None`-unsafe re-reads in the worker pool and `assist` guarded.

### Verification
- Ruff: 0 findings (131 before). Mypy: 0 errors in 49 files (135 before narrowing and fixes).
- `pip-audit -r requirements.txt`: no known vulnerabilities. `npm audit`: 0 vulnerabilities.
- New `tests/test_cli.py` (20 tests): legacy flag mapping (10 cases), demo regression, status/pause/resume/
  stop/shutdown round trip, `start --once` as a full dry run (nothing reaches the portal), lock exclusivity and
  release after SIGKILL, JSON log structure and redaction (message, extras, exceptions, audit events),
  rotation, `doctor`, missing profile, `python -m internpilot --help`.
- `python -m internpilot status` and `doctor` against the real database: correct counts, DRY RUN reported.

## Phase 6 results (2026-12-04)

### Resilience: what was tested and how it behaves
`tests/test_resilience.py` uses real processes and real sockets (7 tests; all pass on SQLite and PostgreSQL):

| Failure | How the test causes it | Behaviour verified |
|---|---|---|
| SIGTERM mid-run | `python -m internpilot start` in a subprocess, signalled while applications are in flight | Exits 0 in about 1.4 s. Nothing left `applying`, nothing `submit_uncertain`, the rest stays queued, no duplicate submissions, browsers gone, lock released |
| SIGKILL mid-run, then restart | `kill -9` while at least one application is in flight | Orphaned Chromium processes exit by themselves. On restart, recovery requeues interrupted jobs and flags any cut off after Submit; the queue finishes. No job submitted twice; every portal submission is verified or flagged for you |
| Second agent on the same data | Start a second `start` while one runs | Refused with "already running" (OS file lock) |
| Portal refuses connections mid-run | TCP proxy in front of the portal starts resetting connections | Run completes; failures recorded as retry/failed/uncertain; when the portal returns, scheduled retries finish the work without duplicates |
| Portal stops answering mid-run | The proxy accepts connections and never replies | Page timeouts are treated the same way; same outcome |
| Discovery during an outage | Proxy refusing | Retried with backoff, counted as a source error, no crash; the next run after recovery finds everything |
| Expired portal session | Saved session cookie the portal rejects (`/session/{jid}` redirects to sign-in) | `needs_login`, nothing submitted; after a fresh session is saved, the retry submits |
| PostgreSQL connections dropped | `pg_terminate_backend` on every agent connection, repeatedly, during a run | The run survives (pool pre-ping reconnects); interrupted work is recovered; no duplicates, nothing stuck |

**Graceful shutdown (new).** The first SIGTERM or Ctrl+C now winds down like an emergency stop for this process
only (nothing is persisted, so the next start runs normally): nothing new starts, and in-flight applications
stop before their next form step or Submit click and return to the queue. A second signal exits at once.
Before this, SIGTERM interrupted applications wherever they were, and the next start had to recover them.

### Profiling and optimizations (only measured bottlenecks)
Benchmark: `scripts/benchmark.py --jobs 24 --latency-ms 300`, 24 simulated applications across 4 portal types.

- **Benchmark CPU accounting fixed.** Phases 0–1 summed CPU over the processes alive at the end, which misses
  every renderer that had already exited. The sampler now keeps the last CPU time seen for each process (and
  samples every 0.5 s, because sampling every 0.1 s cost the agent ~7 s of CPU via psutil's process-table walk).
- **cProfile of the apply stage:** Python spends its time waiting on the event loop (kqueue). Python CPU is 3.2 s
  for 24 applications; the browser does the work. The remaining per-application time is page round trips plus
  fixed waits that exist for real portals.
- **Fixed 2 s sleep after Submit → polling** (`ApplicationAgent._settle_after_submit`). It returns early only
  when the page already shows both a success message and a confirmation number; anything else still gets the
  full 2 s. Wall time at 4 workers: **69.4 s → 62.0 s (−11%)**, p50 latency 9.42 → 8.75 s, same 18 verified
  submissions. The other fixed waits (1.2 s after load, 1.5 s after a resume upload) protect client-side
  rendering and resume-parsing portals found on live sites, so they stayed in Phase 6 (the upload wait was
  made adaptive in Phase 7, once the bisect showed what it cost).
- **Action-center N+1 removed** (`Database.latest_applications`, one query per section). With 400 blocked
  jobs: SQLite **72.2 → 10.3 ms**, PostgreSQL **160.4 → 15.2 ms**; statements **407 → 11**. Regression test
  bounds the statement count.
- **Not changed, on purpose:** Chromium launch flags and media blocking (no measured problem); the dashboard
  queries (Phase 4: 2–13 ms per endpoint on the real database).

**Correction (Phase 7): the slowdown across phases was the code, not the machine.** Phase 6 claimed that the
Phase 1 code re-run more slowly because the machine was in a different state. That was wrong. The Phase 7 final
benchmark ran Phase 0 back to back with the final code, and Phase 0 still took 207 s, the same as on day one;
the final code at 1 worker took 230.7 s (p50 8.36 s vs 6.16 s). A bisect over the phase tags (1 worker, 8 jobs)
gave phase0 69.9 s, phase1–phase5 about 87.8 s each, and phase6 77.2 s. The cause was a fixed 1.5 s wait after every file upload,
added in Phase 1 together with the Ashby re-render fix (resume-parsing portals re-render the form after the
upload). Each application uploads one or two files, so that wait cost about 1.5–3 s per application. Phase 7
replaces it with an adaptive wait (see Phase 7 results).

### M4 MacBook Air (10 cores: 4P + 6E, 16 GB) — workers, CPU, memory
Same benchmark, after the optimization above:

| Workers | Wall time | Throughput | p50 latency | CPU (all processes) | CPU, % of one core | Peak / mean RSS |
|---|---|---|---|---|---|---|
| 2 | 118.3 s | 730/h | 8.32 s | 16.6 s | 14% | 745 / 645 MB |
| 3 (default) | 81.0 s | 1,067/h | 8.42 s | 15.8 s | 20% | 862 / 724 MB |
| 4 | 62.0 s | 1,393/h | 8.75 s | 15.4 s | 25% | 973 / 799 MB |
| 6 | 45.4 s | 1,902/h | 8.53 s | 13.6 s | 30% | 1,239 / 946 MB |
| 8 | 35.8 s | 2,411/h | 8.58 s | 13.1 s | 37% | 1,482 / 1,055 MB |

Scaling is close to linear and per-application latency stays flat, so the M4 is never CPU-bound here (below
40% of one core at 8 workers). Memory is the limit: about **120 MB per worker** on top of about 600 MB.
Changes:
- **Memory-aware worker cap** (`effective_workers`): the pool runs at most as many browsers as fit in memory
  that is free right now, keeping 1.5 GB in reserve, and logs when it caps. On a busy 16 GB Air this prevents
  swapping instead of slowing everything down.
- **`start --keep-awake`** runs `caffeinate -i -w <pid>`, so the Mac doesn't idle-sleep mid-run; it ends with the
  agent, even if the agent is killed.
- The live default stays at **3 workers, 2 per domain**: real portals deserve politeness, and the daily cap is the
  real limit on live throughput. 6–8 workers are fine for dry runs on this machine.

### Soak test: the whole system for 30 minutes
`scripts/soak.py --minutes 30` (SQLite, 3 workers, 300 ms portal latency). `python -m internpilot start` (agent plus
in-process dashboard) runs against a simulated board that adds 12 fresh postings every cycle, while the script
acts like open dashboard tabs: 3 live event streams that reconnect every 2–3 minutes with `Last-Event-ID`,
plus page polling once a second. Full samples: `docs/benchmarks/phase6-soak-sqlite.json`.

| Measure | Result |
|---|---|
| Work done | 216 postings discovered, 212 applications finished (158 submitted to the simulator, 54 waiting on the designed attestation question), 4 queued at the stop |
| Agent errors | **0** error events |
| Agent memory (Python process) | 113.6 MB in the first quarter, 109.2 MB in the last quarter (trend −24.6 MB/h: no growth) |
| Whole tree (agent + Chromium) | peak 873 MB, mean 372 MB; at most 6 browser processes |
| Open files / threads | 23 → 23 (max 25) / 16 → 16 (max 17): no leaks |
| Agent CPU | 3.1% of one core on average |
| Dashboard | 7,473 live events, 37 stream reconnects, **0 gaps**, 1,772 API requests, p50 9.1 ms, p95 20.5 ms, **0 client errors** |
| Shutdown | SIGTERM with applications in flight: wound down and exited 0 in 11.1 s |

The same run on PostgreSQL for 15 minutes (`phase6-soak-postgres.json`): 108 applications finished (81 submitted,
27 waiting on the attestation), 0 error events, agent memory 88 → 78 MB, open files 21 → 16, threads 16 → 12,
3,861 live events with 0 gaps, API p50 10.0 ms / p95 24.9 ms, 0 client errors, clean SIGTERM exit (it was idle).

### Verification
- Full suite: SQLite **195 passed, 2 skipped** (line coverage 87.0%); PostgreSQL **196 passed, 1 skipped**.
  New: `tests/test_resilience.py` (7), the action-center query-count regression, the memory cap.
- Ruff and Mypy clean.

Test hygiene found along the way: fixtures left SQLite connections open (`ResourceWarning: unclosed database`
in the suite output). An autouse fixture now closes every `Database` a test opens; the warnings are gone.

## Phase 7 results (2026-12-04)

Full write-up for the user: `docs/FINAL_REPORT.md`. Short version:

### Final benchmark, back to back with Phase 0
Same harness (`scripts/benchmark.py --jobs 24 --latency-ms 300`), same session. Phase 0 ran from its tag first and
last: 206.8 s and 206.3 s, matching the original 207.1 s.

| Run | Wall | Throughput | Mean / p50 latency | Peak / mean RSS | CPU, % of one core |
|---|---|---|---|---|---|
| Phase 0 (a / b) | 206.8 / 206.3 s | 418/h | 8.55 / 6.15 s | 563 / 492 MB | 8.6% |
| Final, 1 worker | 196.4 s | 440/h | 8.13 / 6.54 s | 590 / 544 MB | 9.7% |
| Final, 3 workers (default) | 66.3 s (**3.1×**) | 1,303/h | 8.18 / 6.52 s | 865 / 739 MB | 22.0% |
| Final, 8 workers | 32.3 s (**6.4×**) | 2,676/h | 8.33 / 6.76 s | 1,467 / 1,014 MB | 38.6% |

All runs: 18 verified submissions and 6 `needs_input`. Matching: 550 → 1,009 postings/s.

### Regression found by the final benchmark, and fixed
The first final run had the 1-worker case **slower** than Phase 0: 230.7 s vs 207.4 s. The bisect and its cause
are in the Phase 6 correction above: a fixed 1.5 s wait after each file upload, added in Phase 1.
`settle()` in `internpilot/ats/forms.py` replaces it. It waits until no request is in flight and the DOM hasn't
changed for 500 ms, at most 1.5 s, and takes about 550 ms on the simulated portals. The simulated resume-parsing
re-render, which fires 300 ms after the upload, still lands inside the wait. The first version passed bound builtins
(`set.add`) to `page.on`, which Playwright rejects. The exception surfaced as "Resume/CV" being sent to the user as a
question, and the portal tests caught it (8 failures). It now uses plain functions.
New test: `test_upload_settle_waits_for_rerender_but_not_longer`.

### Real-portal dry run with the LLM on
`scripts/dry_run_check.py --per-ats 2` (backup copy of the real DB, dry run forced, Submit never clicked):
- 6 applications: Greenhouse 2× dry_run_ok (17 and 27 fields); Ashby 1× dry_run_ok, 1× one consent question;
  Lever 2× needs_input with questions only the user can answer (GPA, offer deadlines, …).
- LLM: 5 Opus calls for written answers, 8,763 input / 3,174 output tokens, **$0.0985 in total, $0.0164 per
  application**. That is 1,753 input tokens per answer vs 2,730 in Phase 0 usage (−36%), and $0.0197 per answer vs
  $0.0257 (−23%). Aggregates only: `docs/benchmarks/phase7-real-dry-run.json`.

### Coverage
Phase 0, measured from its tag: 93 tests, **82.4%** of 2,640 statements. Final: **86.9%** of 5,313.

### Verification
- SQLite: **196 passed, 2 skipped** (533 s). PostgreSQL 17: **197 passed, 1 skipped** (589 s). Skips: the
  PostgreSQL-only connection-drop test, and the semantic-model test (skipped in CI too).
- Ruff and Mypy clean.
- Live submission still disabled (`dry_run: true`).

## Frontend redesign (2026-12-04)

The dashboard went from eight pages of monitoring to three task-focused sections: **Explore**, **Needs
Attention** and **Applications**. Settings sits behind a gear icon. The backend, browser automation, database,
lifecycle, safeguards and orchestration are unchanged apart from the additions listed here.

### What changed
- **Explore (home):** one virtualized table with checkbox, company, position, location, match, posted and status.
  It has server-side search, filters and sort. **Apply**, **Apply selected** and **Apply all** go through a new
  `POST /api/apply`. Apply all always previews its count first (`preview: true`) and asks for one confirmation.
  `GET /api/batch` drives a small *done / total* indicator in the header.
- **Needs Attention:** only items that need a person: sign-in, verification, questions, unconfirmed submissions
  and failures. Scheduled retries are excluded because the agent handles them. Each item has one direct action,
  and the nav label shows the count.
- **Applications:** history, deduplicated per job with an attempt count. The detail panel shows every field as
  entered, the answer's source, the resume, the cover letter, the URL, the confirmation and errors. Filled
  (dry run) and submitted look different everywhere.
- **Settings:**
  - General: the requested controls, with the defaults from `config.example.yaml`.
  - Profile & resume.
  - All settings: the old settings page, unchanged.
  - Diagnostics: the old Monitor, Pipeline and Analytics pages, unchanged.
- **Removed:** the Overview page with its metrics, the old Internships explorer and the old action center. Their
  endpoints remain, and Diagnostics still uses them.
- **Look:**
  - Near-black canvas, off-white text, one blue accent, 1 px borders, 3–6 px radii.
  - Geist via `@fontsource-variable` (no CDN), a stroke icon set, and custom checkboxes and selects.
  - Fade, slide and pop animations that respect `prefers-reduced-motion`.
  - A compact top bar instead of the sidebar.
- **Logo:** an original folded dart (two triangles on a 32-unit grid) in `docs/brand/`. It serves as the favicon
  (`web/public/favicon.svg`, served at `/favicon.svg`), sits next to the wordmark in the app, and heads the README.
- **Backend additions:**
  - `POST /api/apply`, `GET /api/batch`, and `queries.apply_candidates` / `batch_progress`.
  - Migration `0004_answer_sources` (a nullable column).
  - `FillReport.sources`.

### Bugs found while checking screenshots (all fixed)
- The batch popover rendered under Explore's sticky table header. The header's `backdrop-filter` created a stacking
  context below `main`. The header is now `relative z-30` without the blur.
- The native checkboxes sat 2–3 px high in table rows. They are now restyled and centered with flex.
- Score meters looked nearly full for every row because real scores cluster at 75–93. The meter now spans 40–100.

### Verification
- Backend on SQLite: 199 passed, 2 skipped. On PostgreSQL: 200 passed, 1 skipped. Ruff and Mypy are clean, and generated TS types are in sync.
- Dashboard: 28 Vitest tests pass, including Apply all's preview-then-confirm flow, the Needs Attention empty
  state and the answer POST, and the filled/submitted labels. `npm audit` reports 0 vulnerabilities.
- The browser end-to-end test was rewritten for the new UI and passes: resume from the agent menu, Explore search,
  posting detail, Apply selected to a finished 1 / 1 batch, Needs Attention answer and resume, the Applications
  detail, the live gate holding, Diagnostics, and emergency stop. Its screenshots are in `docs/screenshots/`.
- The real database was backed up before migration 0004 was applied (`data/backups/`, git-ignored).

## Functionality audit, repair and Chrome extension (2026-12-04/05)

Work order from the spec: repair → real-site dry runs → simplify the dashboard → extension → standalone service →
notifications → acceptance → install and docs.

### What was broken (and is fixed)
| Problem | Effect | Fix |
|---|---|---|
| Every posting scoring ≥ 75 went straight to `queued_auto` | The agent applied (dry run) to internships nobody chose, and would have kept doing so on every start | `matching.auto_queue` (default **false**): eligible postings wait in Explore; only Apply/Apply selected/Apply all queue. Autonomous mode is opt-in |
| `start` forced the mode to `running` | A restart (login, crash, update) undid Pause and emergency stop | The persisted mode is kept; starting never queues anything |
| Pausing during the sleep between cycles kept the loop sleeping | Discover and Resume did nothing for up to an hour | `_interruptible_sleep` returns as soon as the agent is not running |
| No discover-only action | Refreshing the list meant running a full apply cycle | `discover` control action and `Supervisor.discover_and_score` (runs while paused, not when stopped); Explore's **Refresh internships** button |
| "Open browser" requests were handled only between cycles | A person waiting to solve a CAPTCHA waited for the whole batch | A `human-requests` thread polls every 2 s; one window per job |
| Needs Attention listed questions of submitted or CAPTCHA-blocked jobs, and the badge counted questions (51) instead of applications | Misleading, inflated count | Questions only for `needs_input` jobs; `counts.items` = applications waiting on a person |
| Re-running an application kept stale questions the form no longer asks | Old questions blocked automatic resumption | `dismiss_questions(keep=…)` on every run |
| `ANTHROPIC_API_KEY` only in `~/.zshrc` | A launchd service (no shell profile) would have run with no LLM | `internpilot/secrets.py`: environment, then macOS Keychain; `set-api-key [--from-env]`; doctor shows the source |
| Lever checkbox groups took an option's text as the question; long legal questions became "✱" | Wrong or missing answers on real Lever forms | `SCAN_JS` finds the question label (not an option label); the 400-character cap became 3000 and marker-only text is rejected |
| Lever radios behind an overlay ignored clicks | Required answers silently not entered | `FormFiller._check`: check → label click → set `checked` + events; raises if still unchecked |
| A Cloudflare interstitial (HTTP 403/429, "Just a moment…") was reported as "no application form found" (FAILED) or retried as transient | Workday postings failed instead of asking for a person | `Verifier.challenge_page`; without a person → NEEDS_HUMAN, with a person → wait for the check to clear, then continue |
| Missing deterministic rules seen on real forms | Questions sent to the person or the LLM unnecessarily, or answered wrongly | Graduation month + year, enrollment, embargoed countries, SMS consent (No), visa type for citizens, internship timeframe, final internship, referral yes/no (never answered as a source), and the export-control "U.S. person" definition, which had been answered **No** by the sponsorship rule because its fine print mentions visas |
| A country only in the title ("Internship - France", "(Munich)") | Non-US postings stayed eligible | Title-place check against the non-US list |
| An Open browser click made while no agent was running stayed pending | Found on the first real service start: the agent opened a window and dry-ran that application 13 hours later | Pending requests are dropped at startup (logged); the item stays in Needs Attention |
| Sign-in walls without a saved credential | Ambiguous error | NEEDS_LOGIN with "sign in once; InternPilot never creates accounts or types passwords"; with a person, it waits for them |

### Real-site dry runs (submit=False, copy of the real database)
- **Greenhouse:** two postings reached `dry_run_ok` (27 and 21 fields, checked against screenshots). A third
  stopped on a genuine question (availability for a 6-month January co-op).
- **Ashby:** one `dry_run_ok` (15 fields). Two stop on genuine personal questions (SAT/ACT, a failure story,
  and similar), which the agent must not answer.
- **Lever:** 28 fields filled with 2 genuine questions on one posting, and 24 with 6 on another (offer deadlines,
  high-school name and year, an opinion essay, a date, languages). Before the fixes above, these postings
  produced wrong labels and unentered radios.
- **Workday:** stops at the site's Cloudflare check → NEEDS_HUMAN (correct). Workday also requires creating an
  account, which InternPilot never does, so the form itself was **not** reached or tested.
- **Runway:** disabled and no saved session, so it is untested. It needs the user to sign in themselves.
- The structures that failed on real boards are reproduced in the simulator (`/fixtures/lever-real`,
  `/fixtures/challenge`) and covered by tests.

### Chrome extension and service
- `extension/` (TypeScript, MV3): popup (status, available, attention, progress, Open / Discover / Pause-Resume),
  badge, notifications for verification, questions, sign-in, uncertain, failed and batch complete, each raised once
  (`chrome.storage.local`). A click deep-links to `/attention?job=<id>` or `/applications`.
- Fixed extension ID from the manifest `key` (`amjjnamlgpmgmliiafjojgdlaobcagdo`). The private key is not kept
  or needed for unpacked loading.
- `internpilot/native_host.py`: Chrome native messaging; returns only `{base, token}`, or kickstarts launchd.
- Backend: `GET /api/summary`, `POST /api/ext/control` (pause, resume, discover only). The `DashboardGuard`
  accepts `Authorization: Bearer` with `data/.extension_token` on those two paths only, and refuses any other
  Origin. Chrome sends no Origin on an extension's GET, which was found during acceptance.
- `scripts/install.sh` / `update.sh` / `uninstall.sh`. The LaunchAgent `com.internpilot.agent` uses
  `RunAtLoad` and `KeepAlive {SuccessfulExit: false}`, and runs `start --skip-build --wait-for-lock` (a second
  copy blocks on the flock instead of crash-looping).

### Acceptance run (measured, 2026-12-04 23:18–23:31)
Run with the exact LaunchAgent command under `env -i` (no shell profile, no Claude Code environment, no API key)
against the simulated portals, with the built extension in a separate Chromium profile whose native messaging
host pointed at that instance:
1. Startup only discovered and scored (8 waiting for review, 3 rejected, 0 queued). Nothing was applied.
2. The extension loaded with the fixed ID, connected through the native host, and showed "Running · dry run, 8
   available". Pause and Discover worked from the popup. Discover while paused exposed the sleep bug above.
3. Open InternPilot → Explore; three postings checked → Apply selected 3 → exactly those 3 `queued_auto`, and 9 of
   9 others unchanged. While paused, nothing started.
4. Resume from the popup, then the dashboard was closed. All three finished with no dashboard open (filled /
   question / verification) in 10 s.
5. Badge "2"; notifications `questions:…`, `verification:…`, `batch:…`.
6. `/attention?job=<id>` highlighted the item; answering resumed the application automatically → `dry_run_ok`;
   the detail sheet lists the 7 fields entered.
7. SIGTERM restart: jobs, applications (4 → 4), saved answers and mode were identical.
8. A second `start --wait-for-lock` waited ("waiting for it to exit") instead of running.
9. `kill -9` during `applying` → restart → "Recovered interrupted work: requeued 1" → `dry_run_ok`.
10. Apply twice in a row → `already_queued = 1`; application attempts 1 → 2 (one new attempt, not two).
11. Idle: about 114–137 MB RSS, 0.2–0.6% CPU, no Chromium processes.

**Not tested:**
- Registering the real LaunchAgent and Keychain entry on this Mac. The install script was blocked by the session's
  permission policy, so the user runs it.
- launchd's own restart after a crash (the recovery code path was tested by restarting manually).
- Clicking a real macOS notification banner (the deep link it opens was tested).
- The extension in the user's own Chrome profile.

### Verification
- PostgreSQL 17: **233 passed, 1 skipped**. SQLite: 229 passed, 2 skipped on the full run. The two failures
  (`test_legacy_demo_runs`, `test_start_once_is_a_dry_run`) expected the old auto-queue. The demo and that test now
  opt into `auto_queue` explicitly, and the new `test_start_applies_to_nothing_unless_chosen` checks the default.
  `test_cli.py` then passed 21/21. The headed assist test is deselected locally (no display) and runs in CI.
- New tests: `test_audit_fixes.py` (21 cases), `test_extension.py` (7), and 5 real-structure portal tests.
- Dashboard: 29 Vitest tests (Refresh internships added). Extension: 6 `node --test` tests.
- Ruff and Mypy are clean. `npm audit`: 0 vulnerabilities in `web/` and `extension/`.

### Measured API cost (real usage log, 2026-12-02 → 05)
$2.34 in total: written answers $1.44 (56 calls, Opus), evaluation runs $0.52, eligibility review $0.37 (an early
burst on Opus before routing; now Haiku) plus $0.01 on Haiku.

## Premium redesign, company logos and Chrome side panel (2026-12-05)

Spec: a Framer-inspired (not copied) look with InternPilot's own identity, authentic company logos everywhere,
a Chrome side panel that works next to a logged-in job site, and still only three sections.

### What changed
- **Look.** Canvas #0C0C0C, off-white ink (#F2F1EE) with 60 % / 40 % secondary inks, hairline borders, 8 px
  monochrome buttons (solid off-white primary, 8 % white secondary), uppercase mono column labels, large tight
  page headings (28 px, −0.04 em), 64 px list rows, softer transitions. The blue accent is gone: "accent" is now
  off-white; colour is left to company logos and status dots. Three sections are unchanged; technical pages stay
  under Settings.
- **Company logos** (`internpilot/logos.py`, `GET /api/logos`, `GET /api/logos/<key>.png`, one `CompanyLogo`
  component). Employer-controlled sources only: the job board the posting came from (Lever and Ashby posting
  pages, Greenhouse board logos) or the square icon of a website the employer named. Never a guessed domain.
  HTTPS and public addresses only (each redirect hop checked), 2 MB cap, decoded and re-encoded as PNG, ≥ 48 px,
  cached with failures (retried after 7 days, refreshed after 30). Wide or transparent marks get a light or dark
  tile. Initials until a logo has loaded or when there is none. Postings without an https board link (local
  fixtures, simulated portals) never trigger a fetch. Board display names replace slug-style company names.
- **Side panel** (`extension/static/panel.html`, `src/panel.ts`): matched internships with logos, scores and
  statuses, *Not applied* / *All eligible*, search, select, **Apply selected**, **Apply all** (count shown and
  confirmed; already-queued ones are not counted again). New narrow endpoints: `GET /api/ext/jobs`,
  `POST /api/ext/apply` (calls the dashboard's own apply path), `POST /api/ext/import`.
- **Add to InternPilot** (`internpilot/dashboard/imports.py`): when the active tab is a Greenhouse, Lever or
  Ashby posting, the backend reads it from the employer's public board API, sanitises, de-duplicates and scores
  it. Nothing is applied. Workday is recognised and refused with a reason (account required, no public API).
- **Runway.** Its Terms (§2.3) forbid access other than through its interface and any robot, scraper or other
  automated means, and there is no API or extension program. So nothing reads Runway pages or cookies, and
  `RunwaySource` stays disabled. The panel works beside it: the user clicks Runway's own Apply link and adds the
  employer posting from public data.
- **Permissions.** Added `sidePanel` and host access to the Greenhouse, Lever and Ashby job-board hosts (only so
  the panel can see the active tab is a posting). Still no content scripts, `scripting`, `tabs` or `cookies`.
  `test_manifest_asks_only_for_what_it_uses` pins this.

### Measured
- Logo resolution on the real database (read-only copy): 21 of 25 companies resolved in 13.7 s; 2 publish no
  logo (initials), 2 failed to fetch (initials).
- Side panel flow on a copy of the real data (dry run, no agent running): selecting 2 rows and Apply selected
  moved exactly those 2 jobs to `queued_auto`; Apply all showed "Queue 5", queued the 5 not-yet-queued jobs and
  dropped the count to 0; search with no match shows the empty state. Add to InternPilot on a real Greenhouse
  posting already in the database answered "already in InternPilot" (no second copy); a job-site URL was refused.

### Verification
- New tests: `tests/test_logos.py` (7: sources, tiles, refusals of tiny, SVG and non-image files, no guessed
  domains, failure caching, private-host refusal, endpoints for dashboard and extension), 6 more in
  `tests/test_extension.py` (side-panel list/apply rules, import, link parsing), `web/src/test/logo.test.tsx`
  (initials, load, error fallback), 2 extension `node --test` cases (posting detection, status words, messages).
- Full suite on exactly this commit's files (a clean checkout of the previous commit plus these changes):
  **246 passed, 2 skipped** (SQLite; the headed assist test is deselected locally and runs in CI). Dashboard
  33 Vitest tests, extension 8 `node --test` tests, Ruff and Mypy clean, generated event types current.
- Screenshots reviewed at 2880×1800 on a copy of the real data (kept out of the repo: they show personal
  details); `docs/screenshots/01–08` regenerated from the synthetic e2e run, with generated marks for the
  simulated companies (the simulated portal publishes no logos).
- Fixed while reviewing screenshots: the side panel's hidden posting card and confirm bar were shown because
  `display` rules overrode `hidden`; dark logos vanished on the canvas (hairline ring added); Apply all counted
  jobs that were already queued.


### Look, second pass (2026-12-05)
Feedback: the first pass still read as a generic AI-assistant look (warm off-white, warm greys, Geist, uppercase
mono labels). Changed to match the reference site's register more closely, without copying it:
- True black canvas; pure white ink with 60 % and 40 % white for secondary text; no warm tints anywhere.
- Inter (its display optical size at heading sizes) instead of Geist, 14 px body with slight negative tracking,
  34 px page headings at −0.045 em. Inter is bundled with the extension (`extension/static/fonts`, OFL licence).
- Sentence-case labels instead of uppercase mono; borderless translucent cards (3–5 % white, 12–14 px radius)
  instead of outlined boxes; a borderless 64 px header; white primary buttons with black text, 10 % white
  secondary buttons, 34 px tall.
- The same tokens in the side panel and popup.
- Verified: web tests 33 passed, extension logic tests 8 passed, `test_dashboard_e2e.py` and
  `test_extension.py` 14 passed; screenshots in `docs/screenshots/01–08` regenerated from the synthetic run.
## Candidate intelligence and fewer interruptions (2026-12-05)

Goal: understand the applicant well enough to answer routine form questions truthfully without asking, ask once
for what only the applicant knows, and never invent anything. A focused change to the existing agents, not a
rewrite: the form engine, selectors, portals, extension, UI and logos are unchanged.

### Root causes (from the 145 questions that had paused 45 real applications)
- **Keyword rules answered the wrong question, or answered nothing.** "Are you a current college student…?"
  matched the school rule; "returning to school" or "6-month co-op starting January" had no rule at all.
- **Dropdown options were unknown when the answer was chosen** (react-select loads them on click), so a correct
  answer was rejected as "no matching option".
- **Optional fields were escalated**, and every employer's copy of the same question (salary, relatives, offer
  deadlines) was a separate ask.
- **Short factual questions never reached the model**: only essays did.

### What changed
- **Candidate knowledge base** (`agents/candidate.py`): every fact the agent may state, one per line, each with a
  source (`resume`, `profile`, `user`, or `inferred`). Separate records for the current and previous school, each
  GPA attached to its own school. Facts the applicant states go in the git-ignored `data/candidate.yaml`; a
  readable copy is written to `data/candidate_kb.json` at startup.
- **Hierarchical resolver** (`agents/resolver.py`, used by `ats/forms.py`). In order: an answer you verified (exact,
  then the same question in other words within the same category), profile rules (now checked for plausibility,
  so a school name can't answer a yes/no question), GPA rules, resume skills, and then the fast model reasoning
  over the facts, the posting, the options and the neighbouring labels.
  - A model answer is used only if it cites fact ids that exist, copies an option exactly, respects the field's
    length limit and contains no number missing from the facts.
  - Salary, relatives, legal agreements, privacy notices, background checks, criminal history, referrals,
    accommodations and GPA are never given to the model.
  - The model is also never asked about clearance willingness, the last available summer date, high-school
    details or a context-free date part.
- **GPA by institution.** For the current GPA: a "not applicable" option if one exists, blank if optional, a short
  explanation in a text field. A required range with no truthful option goes to the person, along with a
  one-time choice of whether the previous school's GPA may be used. A previous school's GPA is entered only when
  that school (or "previous") is asked about.
- **Remember once, reuse safely.** Answers you give are stored with a category, a scope and a verified date.
  - Saving one answers every equivalent open question on other paused applications.
  - Employer-specific answers (arbitration, privacy notices, why this company, a "Yes" about relatives) stay with
    that employer.
  - Offer-deadline answers expire after 30 days.
  - A yes/no answer never answers an open question, and a background-check "Yes" never answers criminal history.
  - Answers saved before categories existed match only their exact question.
- **Repairs at fill time.** A dropdown whose options were unknown is read, then re-reasoned with the real
  options. "If you selected Other, please specify" gets what Other stood for. Dated-entry fields take their
  school or employer from neighbouring labels.
- **Written answers.** Undergraduate voice, no buzzwords, the field's word and character limits and bullet format,
  every number grounded in the facts, NO_ANSWER for personal stories the facts do not contain.
- **Matching broadened** to software, hardware, embedded, firmware, FPGA, architecture, test and validation,
  networking, cloud, infrastructure, robotics, AI automation and research. Only required qualifications count
  toward skill coverage; preferred ones add a bonus of up to 0.15. Non-technical and other-discipline titles are
  capped below review. On a copy of the real data (deterministic part): reviewable 79 → 107, skipped 88 → 46,
  rejected 155 → 169 (the extra rejections are existing mandatory rules: co-op terms, graduate-only, non-US,
  graduation year).
- **Metrics** (`python -m internpilot metrics`, `GET /api/metrics/autonomy`), kept off the main dashboard.
  - Every field's resolution is logged to `question_log` (migration 0005).
  - Reported: questions by stage, optional fields left blank, fields that needed you, applications completed
    without help or blocked by verification, and the most common escalations.
  - Two repeat counts: "asked again after you answered" (a memory failure) and "asked on several applications"
    (one questionnaire item each).
- **One questionnaire**: `GET /api/questionnaire` merges every open question across applications by meaning and
  reuse scope. Saved answers are edited and removed under Profile → Verified answers.

### Measured
All runs in dry run on copies of the real database; nothing was submitted.
- **Offline replay of the 129 real escalated questions** (`FormFiller.decide`, no browser, answer cache cleared):

  | | needed you | profile rules | model (validated) | resume |
  |---|---|---|---|---|
  | before (all were escalated) | 129 | – | – | – |
  | rules only, after | 93 | 34 | 1 | 1 |
  | rules + model, after | 48 | 34 | 46 | 1 |

  The 48 that remain collapse into 23 distinct asks (19 general, 4 employer-specific). All are information only
  the applicant has (salary, SAT/ACT, high school, pronouns, last available summer date, willingness to obtain a
  clearance, offer deadlines), legal or privacy acknowledgements, or GPA ranges with no truthful option. Model
  cost of the replay: $0.23.
- **Real portals, 10 paused applications** (Greenhouse, Lever, Ashby; submit=False):

  | | open questions | finished with no question |
  |---|---|---|
  | before | 57 | 0 |
  | after | 16 | 1 |

  Of 307 fields in the final run, 205 came from profile rules, 4 from verified answers, 1 from the resume, 27 from
  the model, 54 were optional and left blank, and 16 needed the applicant (5.2%). None was a question already
  answered.
- **Silent wrong answers found by auditing every entered value** (not visible in escalation counts), all fixed
  with regression tests:
  - degree start and end dates entered as "Bachelor of Science";
  - a values essay given the phone number ("excellence" contains "cell");
  - an optional hiring-accommodation question answered "Yes" (read as an on-site question);
  - "already live in the city" chosen for a relocation question, now resolved by reasoning over the options.
- **Errors caught in replays and fixed before the numbers above**: "able to obtain a clearance" answered from
  current status; "start immediately or by January" answered Yes; ROS exposure inferred from "across"; an end-date
  question answered without an end date; a high-school name answered with the university; a verified internship
  term copied into a location field.

### Not measured
- **Reuse after answering the questionnaire once.** This is covered by tests on synthetic data, not by real
  answers: the applicant has not answered yet.
- **Paused applications still show their old questions.** The 45 applications paused before this change keep
  their open questions until they are answered or retried.

### Verification
- **308 passed, 2 skipped** (the headed assist test is deselected locally and runs in CI).
- `tests/test_candidate_intelligence.py` has 62 regression tests built from the real question patterns, with a
  synthetic transfer-student profile.
- Ruff and Mypy clean.
- The service was restarted on the new code: the database migrated to 0005 (backup kept locally), and no batch
  was started.
- GitHub Actions on 9a8271a: lint, SQLite tests, PostgreSQL tests and the Docker image all green.

## Auto Submit (2026-12-05)

Goal: an Apply click (side panel, Explore) authorizes the agent to fill and submit exactly those applications
where automation is allowed, verify each one and move on. Dry run stays for testing. Built into the existing
agent, worker pool and dashboard; no new layer.

### What blocked submission (root causes)
- **Live mode was one global switch, behind the typed phrase in Settings.** `dry_run: true` (the default) plus
  `auto_submit` decided every job at once. Apply only queued jobs; it never authorized anything. With live mode on,
  jobs the agent queued itself (`auto_queue`) would have been submitted too, so the gate had to stay shut.
- **No switch where Apply happens.** The side panel and Explore could not change the mode; only
  Settings → LiveGate could.
- **No pre-submit validation** beyond the duplicate check and CAPTCHA detection, so turning live mode on meant
  trusting every fill.
- **The verdict kept no evidence**: only a confirmation number and a receipt file, nothing on what confirmed it or
  which checks ran.
- Not causes: the state machine (APPLYING → SUBMITTED / SUBMIT_UNCERTAIN was already allowed), submit-button
  detection, and confidence thresholds (none gate the submit; the resolver pauses on unknowns).

### What changed
- **Per-job authorization** (`submit_authorizations` table, migration `0006_auto_submit`). With Auto Submit on,
  `/api/apply` and `/api/ext/apply` record the batch's job IDs (with a batch ID and source) before queuing. A live
  submit needs Auto Submit on *and* that row; `ApplicationAgent.apply_async` turns anything else into a dry run,
  and `_click_submit` re-checks right before the click. Turning Auto Submit off revokes unused rows first, in any
  process. `cli apply --live` authorizes its one job.
- **Auto Submit switch** (`POST /api/auto-submit`, `/api/ext/auto-submit`): in the side panel, Explore's header
  and Settings (replacing the typed-phrase LiveGate UI). On writes `auto_submit: true, dry_run: false`; off writes
  the reverse. It keeps the gate rules: a dry run in the last 14 days, daily limit 1–50, API budget > 0, and no
  forced `--dry-run`. The auto-apply-threshold rule was dropped because auto-queued jobs are never submitted now.
  The raw `/api/config` path still needs the phrase.
- **Pre-submit checks** (`presubmit_problems`, `ApplicationAgent._presubmit`):
  - the posting: most of the role's words on the page, plus the employer or the posting's own site;
  - the resume: the configured file is a PDF and is the file the form received;
  - profile fields: name, email, phone and school match the profile;
  - required fields: none of the readable kinds left empty;
  - answer sources: allowed ones only; no placeholders; no generated answer on a never-generate category;
  - assessments: an employer assessment inside the form;
  - platforms: ones where the person must submit (Workday and other account portals, LinkedIn, Runway);
  - duplicates and authorization.

  A failure pauses only that job: NEEDS_INPUT, with a question, for empty required fields; NEEDS_HUMAN otherwise.
  In a guided session the person reviews the form and presses Submit, and the agent records the confirmation.
- **Evidence** (`applications.evidence`): the authorization, the posting check, the checks and their problems,
  and the verification (verdict; kinds: confirmation_message / reference_number / confirmation_page; message,
  URL, receipt, screenshot). An unconfirmed submit stores what the page showed, and the job stays
  SUBMIT_UNCERTAIN (never auto-resubmitted, as before).
- **Applications view** groups by job status: Queued, Applying, Needs Attention, Submitted, Submission Uncertain,
  Failed, Filled (dry run). Each job's latest attempt is shown (`job_status` filter on
  `/api/applications/page`). The detail sheet shows the submission record.
- Simulated portals show each posting's title and employer (as real boards do). There are two new portals:
  `/quiet` (accepts the application, confirms nothing) and `/assess` (embedded assessment).

### Measured
All against the simulated portals (`tests/test_auto_submit.py`, `tests/test_dashboard_e2e.py`):
- **Apply → Submitted with evidence.** Auto Submit on, then Apply selected on 4 postings, plus 1 job the agent queued
  itself. Result: 2 submitted and verified (confirmation message + reference number, receipt saved, checks passed,
  batch ID recorded); 1 paused on an attestation (NEEDS_INPUT); 1 paused on a CAPTCHA (NEEDS_HUMAN); the
  unauthorized job filled, not submitted. The portal received exactly 2 submissions.
- **Paused, then resumed.** Answering the attestation in Needs Attention requeued the job; the next pass submitted
  and verified it with no further action. The portal received 3 submissions in total; the CAPTCHA job still waits.
- **Uncertain.** `/quiet` accepted the application but showed nothing. Result: SUBMIT_UNCERTAIN, intent
  `uncertain`, the after-submit page saved. Apply (0 queued), retry (409), another queue pass and a direct live
  apply (duplicate) all sent nothing more: the portal still had 1 submission.
- **Pauses instead of submitting:** an embedded assessment, and a posting whose page shows a different role.
  Both end NEEDS_HUMAN with no Submit click (no intent written).
- **Revocation:** turning Auto Submit off after Apply left the job unauthorized; it was filled, not submitted, and
  turning Auto Submit back on did not revive the old click.
- **In a real browser:** Explore, Auto Submit switch on, Apply selected on one posting, then the running agent.
  Result: Submitted. Applications → Submitted shows the record ("Confirmation message on the page", the SIM-
  reference). The switch then turned off and wrote `dry_run: true`.

### Verification
- Python suite: **322 passed, 1 skipped** (PostgreSQL-only), run as two batches after the last change: the
  affected files, then the rest. `test_assist_mode_clicks_submit_itself` (a headed browser) failed in the second
  run of the affected files and passed in the full run before that. It fails the same way on an untouched checkout
  of `01ea635` (the window closes as soon as it opens); CI runs it under xvfb.
- `test_dashboard_drives_a_dry_run_end_to_end` failed once (a 90 s wall-clock wait expired 19 s into the test,
  consistent with the Mac sleeping), then passed 3 times in a row.
- Dashboard: typecheck and 33 unit tests. Extension: typecheck, build and 9 tests. Ruff and Mypy clean.
  `gen_ts_types --check` up to date.
- GitHub Actions on `ccdb4f3` (run 47608602511): lint, SQLite tests (which include the headed assist test, under
  xvfb), PostgreSQL tests and the Docker image all green.
- The service was restarted on the new code: the database migrated to 0006, there are 0 authorizations, and the
  local `config.yaml` still has `dry_run: true`.

### First real posting (2026-12-06)
- One real Ashby posting, authorized for that job alone with `cli apply --live` (`config.yaml` unchanged, still
  `dry_run: true`). A fresh dry run first filled 16 fields with no open questions.
- Live run: pre-submit checks passed (role and company found on the page, same site, authorization row present);
  the agent clicked Submit, Ashby answered with an image CAPTCHA, and the agent stopped. Result: NEEDS_HUMAN
  ("verification challenge after submit"), submit intent `not_submitted`, the page saved. **Nothing was submitted**
  and no CAPTCHA was attempted. The authorization row stays, so the person can finish it from Needs Attention.
- Dry runs of three more real postings showed answers that should not go out unreviewed, so none was submitted:
  a Greenhouse form asking for a 6-month January start (truthful answer: No); a Lever form with 6 LLM-written essays
  and a saved "Date" answer that is not today's date (the pre-submit check does not test date fields yet).
- **First real submission, confirmed** (Greenhouse, a posting whose 27 answers all come from the profile, each
  checked against the dry-run screenshot and the résumé). Two fixes came out of the run first: a single
  "Physical Address" box now gets the whole address (`788c2f2`), and a Greenhouse emailed-code prompt that sits
  below ~11 kB of job description is now a pause, not SUBMIT_UNCERTAIN (`171e892`; the first live click on this
  posting had been recorded as uncertain while the form was in fact waiting for the code, intent since marked
  `not_submitted` from that evidence).
- The guided live run (`apply(job, submit=True, human=True)`, run from a clean export of `171e892`) re-ran a dry
  run first and checked all 27 answers matched the verified set, then clicked Submit and waited in the open
  window; the confirmation page appeared 36 s after the click (whether Greenhouse asked for the code this time was
  not recorded; the agent types no codes). Result: SUBMITTED in 55 s, intent `confirmed`, evidence kinds `confirmation_message` ("Thank you
  for applying") and `confirmation_page` (`…/jobs/<id>/confirmation`); receipt text and screenshot saved.
- Measured: 1 real application submitted and verified; 1 paused on a CAPTCHA (nothing sent); 0 resubmissions.
- 13 older tests had set live mode and expected the agent's own queue to be submitted. They now authorize first,
  as an Apply click does (`conftest.live_apply`, `authorize_queue`), and a new test checks that an unauthorized
  queue is never submitted. Three test jobs had a title or employer that did not match the simulated posting at
  that URL; the new posting check caught them, and they were corrected.

## Final candidate profile and resume handling (2026-12-06)

Spec: treat the latest resume as authoritative, answer intelligently from it, write like the applicant, never
reuse answers that conflict with the current resume, and make replacing the resume safe.

### Findings
- The resume named in the request was not on disk; the configured `data/resume.pdf` is byte-identical to the
  latest download and matches every detail in the request. `data/profile.yaml` agreed with it on all 54 checked
  items once one skill that is not on the resume was removed from the skills list (that skill's GitHub project stays).
- **Answers given for one company leaked to others.** The profile's fuzzy answer lookup searched every saved
  answer regardless of scope, so a "why do you want to join <company>?" answer could be offered for another
  company's similar question. It now searches only answers that hold for any employer (the resolver already did).
- Saved answers tied to one posting were stored as general (an office choice, a relocation pitch for one city,
  one company's "why us", and a bare "Date" label). They were removed from the local database (backup kept).
- **Relocating for an off-cycle stint was answered Yes.** "Relocate to NYC for 6-12 months starting October
  2026?" matched the relocation rule before the date check; the dates now decide it (No while enrolled).
- Older audit items: a graduation dropdown answered "Future Graduation Date" is deliberate (only offered when
  every listed term ends before the applicant's); a textarea once filled with the school name no longer happens.

### What changed
- `ProfileAgent.fingerprint`: hash of the facts block and the resume file. Generated answers are cached under it,
  so a profile edit or resume replacement retires every answer written from the old version.
- Writing prompt: prefers resume-sourced facts; GitHub-sourced projects only when nothing on the resume fits or
  the question asks for something not on it; the applicant's own per-role "evidence" notes as a hint; no em
  dashes, no restating the question, follows the question's own word limits.
- `internpilot/resume_check.py` and the Settings résumé card: SHA-256 of the uploaded file and a profile-vs-PDF
  check (`pypdf` reads the text).

### Measured
- Profile vs resume: 54 items checked, 0 missing.
- Tests: `tests/test_final_profile.py` (8 new); full suite in a clean worktree with only these changes: 331 passed, 2 skipped (12 min).

### Real dry runs (2026-12-06, three postings: Greenhouse, Ashby, Lever; nothing submitted)
- **The Anthropic API account ran out of credit** ("credit balance is too low"): every written answer fell back to
  the no-LLM template or paused. This blocks autonomous written answers until credit is added (Console → Plans &
  Billing); nothing in the code can work around it.
- Fixed from what the forms received:
  - A permanent-address box whose text mentions "relocation assistance" was answered "Yes" (relocation rule).
    Address boxes are now answered with the address ("city, state, zip" when that is what it asks for).
  - Greenhouse's "Location (City)" got the home-address city; it now gets the current location (as on the resume).
  - "...indicate your current Immigration and Work Authorization status. Verification will be required upon hire."
    was answered "No" by the sponsorship rule because of the word "required"; only "will/do you ... require"
    questions count as sponsorship questions now. The form got "US Citizen" on the re-run.
  - The no-LLM template was typed into "If <company> didn't exist, what would you work on?"; it is now used only
    for a plain "why this company / role" question.
- Re-run of the Greenhouse posting: 17 fields filled, no questions left, every value checked against the resume.

## Outreach (2026-12-06)

Spec: a fourth section to contact relevant recruiters at companies the user picks (interested in or applied to),
with editable presets used as guidance, personalized grounded drafts, and history with duplicate and spam
prevention. LinkedIn must not be automated.

### Options investigated (2026-12-06)
- **LinkedIn APIs:** messaging and people search are partner-only (Sales Navigator / Talent Solutions programs);
  the self-serve tier gives an individual sign-in and posting, nothing to find or message recruiters. Not usable.
- **Automating LinkedIn** (Playwright, Claude in Chrome, computer use, reading its pages or cookies): forbidden by
  the User Agreement, and accounts get restricted. Not done; no content script on linkedin.com either.
- **Hunter.io:** free plan includes the API, 50 credits a month. Domain Search filters by `department=hr` and
  returns name, position, seniority, LinkedIn and source pages; Email Count is free. Free plan: limit + offset at
  most 10. Chosen as the automatic source (user's own key).
- **Brave Search API:** the free tier was replaced in February 2026 by $5 of monthly credit, then $5 per 1,000
  searches, card required. Implemented as an optional source (one search per company; only result titles and links).
- **Google Custom Search JSON API:** closed to new customers; shuts down January 1, 2027. Not used.
- **Apollo.io:** its docs say the older People Search endpoint is not available on free plans, and the newer one
  needs a master API key; its marketing says the API is on every plan. Unclear for a free account. Not used.
- **Public employer pages and the postings already stored:** 0 of the 364 real postings name a recruiter (the
  matches were agency disclaimers), so an extractor would only add false positives. Not used.

### Chosen design
User-controlled. The agent finds candidates from permitted sources (or the user pastes a profile they found with
the provided LinkedIn people-search links), ranks them deterministically by title (`outreach/rank.py`), drafts one
message each, and the user sends it: **Copy and open profile** copies the text and opens the profile (or a people
search, or a `mailto:`) in their own browser; **I sent it** records it. The side-panel integration was not built:
URL matching on the active tab needs the `tabs` permission (Chrome shows it as "read your browsing history") and
adds nothing the clipboard flow doesn't.

### What changed
- Migration `0007_outreach`: `outreach_presets`, `outreach_contacts` (unique per company + normalized name),
  `outreach_messages` (unique `contact_id`: one message per recruiter ever).
- `internpilot/outreach/`: `rank.py` (relevance from title and the kind of internship), `sources.py` (Hunter,
  Brave, LinkedIn link helpers; no LinkedIn requests), `writer.py` (prompt from `ProfileAgent.candidate_block`,
  checks `is_non_answer`, `numbers_grounded`, `validate_generated_answer`, plus em dash, stock phrase, emoji and
  length checks; one retry with the reason; template fallback from profile fields only), `store.py`, `service.py`
  (background run per company, per-company limit 2, daily cap 10 counted at Copy and open, no re-contact by profile
  or email across rows).
- Endpoints under `/api/outreach` in `dashboard/app.py`; keys stored in the Keychain (`secrets.get_secret`).
- Web: `pages/Outreach.tsx` (To send / History / Presets, New outreach drawer, Sources popover), `api/outreach.ts`.

### Measured
- Hunter, live, with its documented `test-api-key`: `domain-search` returns 200 with a fixed sample (Pied Piper);
  the parser refuses it for "Stripe" (wrong company) and parses it for its own organization. `email-count` returns
  401 to the test key, so the free pre-check is only exercised with a real key. No real Hunter or Brave key was
  available; neither source has been run against real data.
- Writer on a copy of the real database with the real profile: the Anthropic API answered "credit balance is too
  low", so no model-written draft could be produced or checked live. The template fallback ran on real data and
  exposed two bugs, both fixed and tested: it copied the posting title's en dash, and one sentence read awkwardly.
- Tests: `tests/test_outreach.py` (14, plus 1 opt-in live Hunter test), `web/src/test/outreach.test.tsx` (5).
- Full suite in a clean worktree (HEAD 1791f5f plus these changes): 346 passed, 3 skipped (12 min 41 s). Ruff and
  Mypy clean; web typecheck, 38 unit tests and production build pass.

### Limitations
- Without a Hunter or Brave key nothing is found automatically: the user searches LinkedIn themselves (one click
  per search) and pastes the profile, name and title.
- Hunter only knows people whose work email appears on public pages; small startups often have none. Its company
  match is checked against the company name, and mismatches are dropped, which can also drop a correct match whose
  domain doesn't resemble the name.
- Relevance comes from the title alone; a title like "Talent Partner" says nothing about interns.
- "Sent" is what the user says: InternPilot cannot see LinkedIn, so it can't confirm delivery or replies.
- The daily cap counts notes opened, not invitations LinkedIn accepted.

## Outlook email, read-only (2026-12-06)

Spec: notice application confirmations, rejections, interview invitations and emailed verification codes in the
user's Outlook, link each to its application, show it on the dashboard, and update a status only when that is
unambiguous. The user's mailbox is a school Microsoft 365 account.

### Options investigated
- **IMAP with a password:** Microsoft turned off basic authentication for Exchange Online; not possible.
- **IMAP with OAuth (`IMAP.AccessAsUser.All`):** works, but grants full mailbox access over a protocol that can also
  flag, move and delete. Graph's `Mail.Read` is strictly read-only. Not used.
- **Microsoft Graph, delegated `Mail.Read`, device-code flow:** read-only, no redirect URI or local web server,
  sign-in happens in the user's own browser. Chosen. Needs an app registration the user owns (client ID only;
  public client, no secret). Borrowing another product's well-known client ID would impersonate that app; not done.
- **Reading Outlook on the web from the Chrome extension:** no consent needed, but brittle DOM scraping of a page
  full of personal mail; not done.
- **School tenants:** many disallow user app registration and require admin consent for `Mail.Read` on apps from
  unverified publishers. InternPilot cannot get around that; it explains the AADSTS error (65001, 90094, 700016,
  7000218, 53003, ...) and the Settings page says so up front.

### What changed
- Migration `0008_mail`: table `emails` (unique Graph message id, kind, code, match, linked job/application, the
  action taken, a 600-character snippet; no full bodies).
- `internpilot/mail/`: `graph.py` (device code, token refresh, two GETs), `classify.py` (rules for six kinds, code
  extraction, ATS sender list, LLM fallback prompt), `match.py` (company by name or sender domain, then posting
  title), `service.py` (sign-in thread, Keychain refresh token with rotation, sync from a watermark, relevance
  filter before any body is read, status updates, background polling).
- Lifecycle: a new actor `email` may move only `submit_uncertain` or `needs_human` to `submitted` (ADR-033).
  Everything else about protected states is unchanged.
- Agent: a mail thread next to the heartbeat polls every 120 s while connected, 20 s while an application started
  in the last hour is paused on verification. Notifications for interview, assessment and code emails.
- Dashboard: `/api/mail` (status, connect, cancel, disconnect, sync, emails, dismiss); `/api/attention` gains
  `emails` and `code_email` on paused applications; `/api/jobs/{id}` gains `emails`; `mail` section editable in
  config (client ID must be a GUID). Web: Settings › Email, "From your email" in Needs Attention, the code next to
  the paused application, an Emails tab in the job drawer.

### Measured
- Tests: `tests/test_mail.py` (14: rules, code extraction negatives, injection text, matching, device-code sign-in,
  token rotation, a confirmation settling the right one of two applications, an ambiguous confirmation changing
  nothing, unrelated mail never opened, the code on the paused job and never in the activity log, rejections and
  invites without status changes, LLM fallback only labelling and never seeing rule-labelled mail, a revoked
  refresh token disconnecting, the `email` actor's limits, settings endpoints) and `tests/test_mail_e2e.py` (1
  browser test: set up, sign-in code shown, connected sync, code in Needs Attention). Microsoft is an
  `httpx.MockTransport`; no real mailbox is touched.
- Sync cost (synthetic: 300 new messages, 60 about 200 known applications, mocked Graph, median of 3): 1.3 s, 60
  bodies read (only the relevant ones), 20 uncertain submissions settled.
- The browser test found a real bug, fixed: saving the client ID did not refresh the Email page.
- Full suite in the shared checkout (HEAD cef7190 plus these changes and an unrelated uncommitted hunk from another session): 365 passed, 2 skipped (13 min 10 s). Ruff and Mypy clean; web typecheck, 38 unit tests and production build pass.
- CI run 47689807284 (commit af59af6): lint, test, postgres and docker all green.
- **Not yet verified with the real mailbox.** That needs the user's own app registration and sign-in; whether the
  school tenant allows consent for `Mail.Read` is unknown until then.

### Limitations
- A school tenant may block consent; then this feature cannot be used without IT approval.
- Matching relies on the company name or its own email domain; a recruiter writing from a staffing agency's
  domain without naming the company is not linked.
- Only the label comes from the model; a code that the rules cannot find (for example, only inside an image or
  behind a link) is not shown.
- An emailed code is shown, never typed, so a live submission paused on one still waits for the user.

## Application obstacles (2026-12-06)

Spec: resolve recoverable browser, session, navigation and form errors without the user; tell real CAPTCHAs from
ordinary errors; never retry an unresolved security challenge; when a human check is unavoidable, keep the filled
application in Needs Attention, carry on with the batch, let the user clear it from the Chrome extension, and
submit automatically afterwards.

### What the history showed
Every non-submitted real application was read back (`applications.error`, `evidence`, the activity log):
- **5 Ashby "no form" failures were a temporary refusal, not a missing form.** The page body said submission was
  "unavailable at this time"; the agent reported `no application form fields found` and gave up for good. Four of
  them (Etched ×2, illumio, contoro) are still FAILED for that reason.
- **One Ashby form rendered client-side after more than 10 s** ("Fetching application form"), past the fixed wait.
- **Ashby answered 3 of 3 Submits with a reCAPTCHA image challenge.** Each attempt was a fresh submit, so retrying
  only provoked more challenges.
- **Greenhouse sent an emailed security code** ("confirm you're a human") after Submit on one application.
- A CAPTCHA seen on the form before Submit (an Arkose or reCAPTCHA iframe that loads with the page) stopped the run
  before anything was filled, so even a dry run produced nothing to review.
- Playwright errors such as "Target page, context or browser has been closed" and "Execution context was
  destroyed" were classified as permanent.

### Options investigated
- **Ashby and Greenhouse application APIs:** both require the employer's API key; not available to applicants.
- **Stealth plugins, headed mode or slower typing to lower the bot score:** that is evading bot detection; not done.
- **Typing the emailed code automatically** (read-only Outlook can find it): that would answer a human check on
  the user's behalf, and ADR-033 says codes are shown, never typed. Not done.
- **Kept:** the agent does all the work around the check, and the person does only the check.

### What changed
- `verification.challenge(page)` names the kind (hCaptcha, Cloudflare check, Arkose puzzle, reCAPTCHA image
  challenge, reCAPTCHA checkbox, emailed security code); an invisible reCAPTCHA badge still is not one.
- Temporary refusals ("temporarily unavailable", "too many requests", "try again later", ...): reload once; if the
  portal still refuses, retry later with backoff and put that host on a 20-minute cool-down so the rest of its
  queue waits without spending a browser or a retry.
- The form wait extends to 30 s while the page says it is loading.
- Starts on one portal host are spaced at least `per_host_start_seconds` (20 s) apart, so a batch does not
  set off the rate limit in the first place; other hosts start freely.
- A browser hiccup before Submit (closed or crashed tab, destroyed context, detached frame, timeout) starts the
  application over once in a fresh tab, recorded in `evidence.recovered`. Never after Submit was pressed.
- A CAPTCHA on the form no longer stops filling: the form is filled, the dry run finishes, and a live run parks in
  Needs Attention with nothing sent.
- A CAPTCHA after Submit parks the filled application (NEEDS_HUMAN, `evidence.challenge` with kind, stage and host)
  and remembers the host for 24 h; later live applications there are filled and parked before Submit instead of
  provoking another challenge. Emailed codes are per application and do not mark the host.
- Guided session: after the person clears the CAPTCHA, the agent presses Submit again if the form is still there
  (at most 3 times); when an emailed code is typed into the code box and stays unchanged for 3 s, it presses the
  portal's Submit/Verify button. The confirmation check then records the outcome as before.
- Chrome extension: a "Needs you" section lists paused applications with the kind of check, how much is filled and
  any emailed code found by Outlook; **Verify** opens the guided session (`POST /api/ext/verify`) and the panel
  says how it ended (`state.human_session_last`). With Auto Submit on, pressing Verify on one application
  authorizes that one application.

### Measured
- 8 new browser tests against new simulated-portal fixtures (`/fixtures/busy`, `/slow`, `/gate`, `/code`): a busy
  portal reloaded and submitted; a portal that keeps refusing retried later while a second application on another
  host submits; a slow client-side form waited for; a CAPTCHA after Submit parked with nothing sent and the next
  application on that host parked before Submit; the guided session submitting after the CAPTCHA clears; an
  emailed code typed and submitted; a CAPTCHA on the form filled in a dry run; a crashed tab recovered in a fresh
  tab. Plus 1 extension API test and 3 side-panel logic tests.
- A per-host start spacing (default 20 s, `application.per_host_start_seconds`) so a batch no longer opens 16 Ashby
  forms in 3 minutes; other hosts are not held up (unit test with a stub applier).
- Browser suites (portals, workers, resilience, Auto Submit) in the shared checkout: 55 passed, 1 skipped, 2 failed
  (11 min 38 s). One was a new test using a fixture whose page did not show the role, so the pre-submit role check
  stopped it first; fixed and re-run green. The other is `test_assist_mode_clicks_submit_itself`, which needs a
  display (known issue; CI runs it under xvfb). The committed tree alone (other sessions' uncommitted work removed):
  Ruff and Mypy clean, extension build and 12 logic tests pass, 23 of the 24 targeted tests pass (the 24th is
  the fixture fix above).
- CI run 47715392601 (commit 6010d16): lint, postgres and docker green; the test job hit its 20-minute timeout.
  The CLI and resilience tests (and `scripts/soak.py`) write their own agent config, which lacked the new
  `per_host_start_seconds: 0`, so every simulated application (all on one local host) waited 20 s. Later runs passed
  only after the timeout was raised to 35 minutes, at about 24 minutes. Fixed in those configs; locally
  `tests/test_cli.py` and `tests/test_resilience.py`: 27 passed, 1 skipped (6 min 52 s).
- CI run 48375222034 (commit d4d5a73): lint, test, postgres and docker all green; the test job took 18 min 40 s
  (24 min before the fix).
- **Not yet verified on a real portal.** The four misclassified Ashby jobs and the three paused ones can be
  requeued or verified from the side panel to test it for real.

### Limitations
- A human check still needs the person; the agent only makes it one click and one check.
- The host memory is coarse: one CAPTCHA marks the whole site for 24 h, including other employers on the same ATS.
- The busy and loading phrases are an English list; an unlisted wording is still reported as a missing form.

## Outlook email, complete (2026-12-06)

Spec: finish the read-only Outlook integration: persistent secure connection, seven labels (application
confirmation, interview invitation, recruiter response, assessment invitation, rejection, application status
update, needs your attention), accurate association with the company and internship, shown in Applications and
Needs Attention and the extension. Built on af59af6.

### What changed
- Labels: `classify.py` now has the seven kinds (an emailed code is "needs attention" with the code; offers, forms
  and documents too). A person replying (not a no-reply/shared mailbox) is a recruiter reply even when the text
  mentions the status. Job alerts are recognised and dropped. With no rule and no model, an email from a linked
  employer is only kept as a status update when it plainly says "your application".
- Association: `match.Matcher` is built once per sync. It matches the posting's own ID or link first (Greenhouse,
  iCIMS, Lever, Ashby, Workday R-numbers, from the job's apply URL), then the company by name, own domain (also
  hyphenated) or ATS tenant (sender or links), then a stemmed title among that company's jobs, most specific first.
  Jobs kept or applied to outside InternPilot are candidates after InternPilot's own applications. A sender reached
  through Outreach (by email address) is a recruiter reply for that company.
- Reliability: a 15-minute re-read window before the watermark (late deliveries), Retry-After backoff on 429/503,
  and an email confirmation now also marks the attempt itself submitted (the drawer said "Submission unconfirmed"
  after the job was settled: found by the browser test).
- UI: Applications has a "Latest email" column and a "From your email" section in the drawer; Needs Attention lists
  invitations, recruiter replies and actions; the extension summary includes those emails (badge count matches the
  dashboard; one notification per email, opening Needs Attention).
- CLI: `internpilot mail status|connect|sync|recent`, which uses the same database and Keychain as the service, so
  connecting needs no restart.

### Measured
- Labelled corpus (`tests/test_mail_corpus.py`, 32 synthetic emails written for the hard cases, rules only): labels
  32/32, association 27/27. Written by the same person as the rules, so it is a regression floor, not an accuracy
  estimate; the real mailbox is the measure.
- Tests: `test_mail.py` 14, `test_mail_corpus.py` 1, `test_mail_e2e.py` 1 browser test (now also Applications);
  extension logic 10 (one new). Ruff and Mypy clean.
- Full suite: 380 passed, 2 skipped, 1 failed in 18 min. The failure is an application-agent CAPTCHA test
  (`test_portals.py`, not touched here) that passed when re-run alone: a timing flake under load. Web typecheck
  clean; extension 18/18.
- Real mailbox: not yet run. The registration (single tenant, public client flows on, delegated Mail.Read) works
  up to Microsoft's sign-in, where the school tenant shows "Approval required": an administrator must consent to
  Mail.Read. The request was sent; until it is approved the device-code poll only sees authorization_pending and
  the code expires. That attempt also found the single-tenant `organizations` problem fixed in de2d3cd. Rerun with
  `python -m internpilot mail connect` once approved.

## Gmail as the mailbox (2026-12-06)

Spec: the school tenant requires an administrator to approve Mail.Read, so the user chose to use their personal Gmail
from now on: read Gmail (read-only), and switch the applications that were not yet submitted to the Gmail address.

### What changed
- `mail/gmail.py`: Google OAuth for installed apps (loopback redirect to a one-shot `127.0.0.1` listener, PKCE S256,
  a random state; any request without it gets a 400) and read-only Gmail: `gmail.readonly` plus `openid email`, GETs
  only. Message metadata is converted to the shape the Graph client returns, so rules, matching, storage and every
  view are shared. Bodies: the text/plain part, else HTML with script/style removed and tags stripped (never
  rendered). RFC 2047 sender names and subjects are decoded.
- `mail.provider` (`gmail` | `outlook`), `mail.google_client_id` (validated), the client secret only in the Keychain
  (`gmail_client_secret`) or `INTERNPILOT_GMAIL_CLIENT_SECRET`. Refresh tokens per provider in the Keychain.
  Switching provider starts the new mailbox from its look-back window (the watermark and account are reset).
- Gmail lists IDs newest first; the oldest unseen are read first, and IDs already looked at (kept or not) are not
  fetched again, so the 15-minute re-read window costs one list call.
- Settings › Email: a Gmail | Outlook switch, Gmail setup steps, client ID and secret fields (the secret is posted
  once to `/api/mail/gmail-secret` and never returned), and an "Open Google sign-in" button while waiting.
  `python -m internpilot mail connect` opens Google's page; `mail gmail-secret` stores the secret from a hidden prompt.
- Google errors explained in plain words: invalid_client, invalid_grant (including the 7-day limit for apps in
  Testing), access_denied (add yourself as a test user), org_internal, redirect_uri_mismatch.
- Local data (not in the repository): the profile email is now the Gmail address; 172 application attempts that
  were never submitted had the old address replaced in their stored answers (backup taken first); the 15 submitted
  ones keep the address the employer received. `config.yaml` has `mail.provider: gmail`.
- CI: the test and Postgres jobs had grown past their 20/25-minute limits (cancelled since 6010d16); both are 35.

### Measured
- `tests/test_gmail.py` 8 (sign-in with a real request to the loopback listener, wrong state refused, declined
  sign-in, sync and matching, no refetch, invalid_grant, provider switch, helpers, the secret endpoint);
  `test_mail_e2e.py` gains a Gmail settings browser test. Outlook tests unchanged and passing.
- Full suite: 390 passed, 2 skipped, 4 failed. Three passed when re-run alone (timing under load); the fourth,
  `test_resilience.py::test_sigkill_mid_run_then_restart_recovers`, fails the same way on the committed code
  without these changes, so it is not from this work.
- Real mailbox: not yet; waiting for the user's Google Cloud OAuth client.

## Gmail on the real mailbox (2026-12-07)

Spec: connect the user's Gmail, read it, and check every result against the actual emails.

### Setup found on the way
- Google shows an OAuth client secret once; afterwards only `****abcd`. The guide now says to use **Add secret**.
- Two paste mistakes at the hidden prompt: the client ID pasted as the secret (Google: `invalid_client`), and the
  secret pasted twice. `mail gmail-secret` and the dashboard refuse the first and keep one copy of the second.
- An app in Testing with no test users gives `Error 403: access_denied`; the error text names Audience › Test users.
- `mail connect` exited while its own first sync ran in the background (daemon thread), cutting it short; it now
  waits for that sync.
- Gmail's per-user quota answered 403 "Quota exceeded … Units per minute per user" after ~600 metadata reads in a
  minute. A 403 quota/rate error is now a 60 s backoff like 429, instead of an error on every check.

### Measured on the real mailbox (30 days, no company names here)
- ~1,080 messages listed (metadata only), 6 kept after the fixes below, every one checked by reading it.
- Labels: 4/5 right at first. A rejection ("made the decision to not move you forward") was labelled a confirmation:
  the rejection rule required "move forward" with nothing between. Fixed (also "not move your application
  forward", "unable to move … forward", "decision not to …"). Now 6/6.
- Links: 2/5 right at first. (a) A company with one real (submitted) application and several dry runs: the plain
  "Thank you for applying" and its security-code email were "ambiguous" and pinned to a dry-run job, which then
  showed them as its latest email. Dry runs never reach the employer, so only real applications (a live attempt or
  marked submitted) count; an ambiguous email is now linked to no job. (b) A rejection for a role applied to outside
  InternPilot was pinned to an unrelated application at that company; an email that names a different role than the
  only real application stays unlinked. Now 6/6 (3 linked to the right application, 3 correctly unlinked: companies
  or roles InternPilot never applied to).
- Missed: a search of the same 30 days for application-like subjects and ATS senders found 23 messages; 18 not kept.
  17 were right to skip (job alerts, shopping "offers", account notices, a careers-portal account email). One was a
  real confirmation from a company's own careers domain for a role applied to outside InternPilot. A subject that
  says it is about an internship application ("Thank you for applying" + "Intern") is now relevant on its own; card
  offers ("Thank you for applying for the Platinum card") and job alerts are still dropped.
- `mail rematch` re-labels and re-links stored emails with the current rules (from their snippets; no status change);
  it fixed the stored rows after these rule changes.
- Corpus: 39 labels, 32 links, all right (new cases for each fix above, with made-up companies).
- Full suite: 397 passed, 2 skipped; Ruff and Mypy clean.

## Recruiter discovery and the side panel Outreach section (2026-12-06)

Spec: when a company is selected, find its actual recruiters independently (university, campus, early-career,
technical and internship recruiters first, for a Computer Engineering student seeking software and hardware
internships), verify name, profile link, current employer and title, specialization and region, never invent or
include former employees, flag uncertainty, rank by relevance, and return direct LinkedIn profile links rather than
a search page. Three verified recruiters beat twenty random ones. Connect LinkedIn by an authorized method only.
Same workflow in the Chrome side panel. CI for f790c9c (the presets one-liner) was green: run 47688831681, all 4
jobs.

### Options investigated
- **LinkedIn APIs:** unchanged since the Outreach section above. Sign In with LinkedIn (OpenID Connect) is the only
  product open to an individual, and it returns name, email and photo; people search and messaging are partner-only.
  A "connect LinkedIn" button would add an OAuth app, a token to protect and nothing usable, so there is none. The
  authorized connection is the user's own signed-in browser, which profile links open in.
- **Anthropic web search tool** (`web_search_20260209`, dynamic filtering, $10 per 1,000 searches plus tokens): real
  search results with URLs and titles the code can check, server-side, and on the key the project already has.
  Chosen.
- **Brave Search / Hunter (user's own keys):** kept as optional extra sources; still not run with real keys.
- **Fetching LinkedIn profiles to verify them:** forbidden (automation of linkedin.com). Verification uses only what
  search engines show about a profile: its URL and result title ("Name - Title - Company").

### Chosen design
The model researches; plain code decides. `outreach/research.py` gives Claude Opus 5.5 (medium effort) the web
search tool (at most 12 searches, US user location) and one strict client tool, `report_recruiters`, for at most a
handful of people with the profile link copied from a result, title, location, focus, evidence links, why they are
current, and doubts. `verify()` then checks each person against the search results the model actually received and
drops anyone whose link never appeared, whose name doesn't match that result, who is marked former, who is outside
the US, or whose title or headline is not a recruiting role for engineers or students. Confidence is Verified
(headline shows the company and a second source confirms), Likely (one of the two, or no title) or Unconfirmed
(nothing confirms, or sources conflict, e.g. a headline "Software Engineer @ Texas Instruments"). The model never
chooses the badge.

### What changed
- `outreach/research.py` (new): the research loop (handles `pause_turn`, one nudge if it ends without a report),
  `verify()`, name matching, result-title parsing, title cleaning (commentary such as "exact title not shown" is
  removed, so an untitled person scores by focus and is capped at Likely), cost and time accounting.
- `llm.py`: `tool_turn()` for server-tool requests, cost including searches; `recruiter_research` has its own daily
  allowance (`research_budget`, default $5, 1 to 25) excluded from the shared $3 budget.
- Migration `0009_recruiter_research`: confidence, headline, location, focus, evidence, checks, doubts and
  verified_at on contacts; table `outreach_research` (one row per run: time, searches, tokens, cost, kept, dropped
  with reasons, queries, notes).
- `outreach/service.py`: three companies researched in parallel; research reused for 14 days (**Look again**
  refreshes; a reused run reports what it reused at $0); Find no longer drafts on its own: the user ticks recruiters
  and **Write N messages** (`/api/outreach/draft`, at most 25, nobody already contacted). The writer gets the
  recruiter's focus ("recruits interns and new grads").
- `rank.py`: "Hiring interns / new college grads" headlines count as recruiting (a TI university recruiter was being
  dropped).
- Web Outreach page: Find recruiters drawer (history plus any typed company), research line per card, badges,
  **Why this person** (checks, research note, evidence links), "N left out" with reasons, selection bar with preset
  and **Write N messages**, Research spend per day in Sources.
- Extension: **Explore | Outreach** switch; `src/outreach.ts` (its own module, so the Explore code is untouched) and
  `outreachLogic.ts`; endpoints `/api/ext/outreach*` opened to the extension token (find, draft, edit, open, mark,
  dismiss, history; not presets, settings or keys). No new permission: `chrome.tabs.create` needs none.

### Measured (real companies, copy of the real database, 2026-12-06)
| Company | Time | Searches | Input / output tokens | Cost | Kept / reported | Dropped by verification |
|---|---|---|---|---|---|---|
| Lightmatter | 34.9 s | 10 | 105,863 / 2,364 | $0.57 | 1 / 1 | |
| Samsung Semiconductor | 49.8 s | 12 | 123,514 / 4,190 | $0.70 | 5 / 6 | 1 |
| Texas Instruments | 62.2 s | 11 | 145,164 / 3,740 | $0.77 | 4 / 4 | |
| NVIDIA | 55.3 s | 10 | 86,902 / 3,887 | $0.53 | 8 / 8 | |
| Garmin | 43.4 s | 11 | 61,945 / 3,396 | $0.43 | 7 / 7 | |
| Lockheed Martin | 56.5 s | 11 | 119,026 / 4,076 | $0.67 | 6 / 7 | 1 |
| Samsung Semiconductor (after the title fix) | 53.0 s | 11 | 65,091 / 3,398 | $0.44 | 5 / 5 | |
| Qualcomm | 52.6 s | 12 | 137,775 / 3,235 | $0.74 | 2 / 3 | 1 |

- The first six ran together, three at a time: 118.8 s wall for all six. Average per company over the eight runs:
  $0.61 and 51 s. Input tokens (search results) are about two thirds of the cost.
- The model itself left out people it found to be former or moved (for example one recruiter now at another AI
  company), and said so in the card notes.
- Manual check of a sample of 10 kept recruiters, using independent web searches: 4 confirmed by a non-LinkedIn
  source (Lightmatter's own event page, NVIDIA's blog, an org chart site, a profile aggregator), 0 contradicted, 6
  could not be checked (not indexed outside LinkedIn, or the search tool declined name lookups). One search turned
  up a different person with the same name at another company: same-name confusion is a real risk when only one
  source mentions someone, which is why one source caps a person at Likely.
- Confidence differs between runs of the same company (the model's searches vary); contacts accumulate across runs
  and the newest verification wins.
- Bugs found by the real runs (all fixed, with tests): titles carrying commentary inflated scores; a "Software
  Engineer @ TI" headline didn't register as a conflict; a university recruiter whose headline said "Hiring Interns
  and New College graduates" was dropped.
- Side panel, clicked through in the browser pane against a scratch copy of the database with a stubbed `chrome`
  API: tab switch, Find recruiters (history list with logos, search, **Add** for a typed company, the request
  body checked), Why this person, select two, preset, **Write 2 messages** (two real drafts, student voice, "interested"
  because there is no Garmin application on record), **Copy and open profile** (opens
  `https://www.linkedin.com/in/<handle>`, never a search), **I sent it**, **Skip**, **Not relevant**, **Look again**
  (sends `refresh: true`), History. Fixed along the way: the posting strip showing under Outreach (Needs you
  stays in both views, since a verification waiting on the user must not go unnoticed), list jumping to the top on
  every update, the status note scrolling out of view, a monospace textarea.
- Tests: `tests/test_recruiter_research.py` 8 (verification keep/drop cases, a small company's head of talent, paused
  turns and cost, nudge and unavailable, the full API flow, the separate allowance, the extension-token workflow and
  the paths it must not open); `test_outreach.py` 14 + 1 opt-in; web `outreach.test.tsx` 6; extension 18 (5 new).
- Full suite: the working tree with every session's edits, 384 passed, 2 skipped (20 min 29 s); commit 950804d
  alone in a clean worktree, 380 passed, 4 skipped (19 min 44 s). Ruff and Mypy clean; web typecheck, 39 unit
  tests and build pass; extension build and 18 tests pass.
- CI's PostgreSQL job then failed the new extension-token test (run 47769537733). Reproduced on a local PostgreSQL
  17: 5 of 15 runs failed. Cause: `view()` read the recruiters before the run state, so one response could say the
  run had finished while listing recruiters read before it ended (the side panel would show a stale list until its
  next poll). Fixed by reading the run state first; 20 of 20 runs pass. The tests now wait on a deadline, not a
  count.
- The next CI run (47945857687) failed the API-flow test on SQLite: two companies are researched in parallel and
  the fake model served one shared script, so which company got which report depended on thread timing (a test
  bug, not the service). The fake now keeps a script per company; 15 of 15 runs pass on SQLite and 12 of 12 on
  PostgreSQL.

### Limitations
- Verification can only be as current as the search engine's copy of a profile; someone who left last week can
  still look current. Unconfirmed is shown, not hidden, so the user decides.
- About $0.61 and a minute per company; the allowance stops research for the day when reached.
- Results vary between runs; **Look again** can find different people.
- Sending stays manual: copy, open profile, paste, send, **I sent it**. InternPilot cannot see delivery or replies.

## Discovery gaps, search scope and verified logos (2026-12-10)

### Why Microsoft internships "found nothing"
1. Explore search matched the whole query as one substring of one field: "Microsoft internships" = 0 rows,
   "Microsoft" = 11.
2. careers.microsoft.com is an Eightfold site (apply.careers.microsoft.com). No reader covered Eightfold; the only
   Microsoft postings came from the community list (7).
3. URL dedupe matched the generic link `https://apply.careers.microsoft.com/careers`, so different roles became
   duplicates (37 rows across employers).
4. Low-match postings were hidden by the default filter with no explanation.

### What changed
- Eightfold reader (`/api/pcsx/search` + `position_details`, allowed by robots.txt), paced 1.5 s per host, Retry-After
  honoured. Boards are seeded from postings already stored (`seed_from_postings`).
- Dedupe by URL only for posting-specific links (`specific_url`); `repair_generic_duplicates` relists wrong merges.
- `clean_company` ("Raft Company Website" -> Raft); employers' published names replace board slugs.
- Search matches every word in any field; `/api/explorer` returns `search` (hidden counts by status, employer last
  read); Explore shows it with "Show everything matching".
- Logos: verified official domain only (board, the employer's own sites, the Wikidata official website when it
  agrees with the employer's links or is made from the exact name), square icons >= 96 px, the Commons-rendered
  recorded icon/logo, blank-image refusal, 6 h retry for temporary failures, kept logo on a failed refresh.
- Matching: a non-US ISO country code at the end of a location ("Tampere, Pirkanmaa, FI") is outside the US.

### Measured (copy of the real database, 2026-12-10)
- Microsoft site: 68/68 of its US internship postings present after one read (97 intern postings read, 166 s).
- One discovery pass with the directory and community list: 350 boards (153 Greenhouse, 125 Ashby, 40 Lever,
  19 SmartRecruiters, 13 Eightfold), 5,024 postings checked, 775 new, 67 changed, 11 closed, 5 board errors, 372 s.
  Eightfold internships: NVIDIA 218, Micron 205, Qualcomm 116, Microsoft 96, Ericsson 47, Eaton 29, Boston
  Scientific 18, PayPal 7, John Deere 5. Netflix, NetApp and Millennium answer no search API (reported as errors).
- Search "Microsoft internships": 19 shown (eligible), 105 more reported as hidden (13 duplicates, 82 ineligible,
  10 skipped). "nvidia intern": 38 shown, 201 hidden.
- Logos, before (old cache, same database): eligible companies 132/674 (20%), all 157/1,094 (14%), big eight 0/8.
  After, resolved from scratch: random sample of 60 eligible companies 9 -> 39 (65%; 2 more only rate-limited);
  NVIDIA, Microsoft, Apple, Amazon, Intel, Google resolved; AMD and Meta have no postings in the data. All 44
  stored logos in the sample checked by eye: each is the right company's mark.
- Tests: full suite on a clean export of `1172f16`: 516 passed, 4 skipped (CI not run: Actions billing).

### Limitations
- Wikimedia rate-limits anonymous clients; at one request per 2 s the first logo pass over ~1,000 companies takes
  hours. Logos appear as they are found.
- Companies whose only links are Workday or iCIMS and whose Wikidata website is not made from their name (for
  example Schweitzer Engineering Laboratories, selinc.com) show initials.
- Postings scored before the location fix keep their status until `internpilot recheck` runs.

## Decisions (ADR log)
- **ADR-035 The model researches, code verifies.** Recruiter research uses Claude with web search, but a person is
  kept only if plain code finds their LinkedIn link among the search results the model received, with a matching
  name, no "former", a US location and a recruiting title. The badge comes from the checks, not the model. Fewer,
  checked people over more, guessed ones; no LinkedIn sign-in, because the only API open to individuals gives
  identity and nothing to search or message with.
- **ADR-034 A human check is parked, never bypassed.** The agent fills the form, then stops with nothing sent and
  hands the application to the person. It does not retry an unresolved check, and remembers for 24 h a site that
  answered Submit with a CAPTCHA so it stops provoking it. In the guided window the person does only the check;
  the agent presses Submit afterwards. Pressing Verify on one application with Auto Submit on is the Apply click
  for that one application.
- **ADR-033 Email informs, it does not act.** Outlook is read with `Mail.Read` only, and email text is untrusted.
  Rules label it; the model may only choose a label. The single state change email may cause is settling a submission
  already in doubt (or paused on its verification step) as Submitted, and only on an exact employer confirmation,
  because that narrows doubt and can never cause a submission. Codes are shown, never typed.
- **ADR-032 Outreach drafts, the user sends.** LinkedIn forbids automation and offers individuals no messaging
  or search API, so the agent stops at a ranked list and a grounded draft. One click copies the note and opens the
  recruiter's page in the user's own browser; the user sends it and records it. Sources are only those with a real
  API and the user's own key.
- **ADR-031 Facts carry their source; the model may only cite them.** Every statement the agent can make is a
  numbered fact with a source. A model answer must name the facts it relies on, and is discarded if a cited id
  does not exist or a number is not in the facts. This makes "do not invent" checkable rather than a prompt plea.
- **ADR-030 Some questions never go to the model.** Salary, relatives, legal and privacy acknowledgements,
  background and criminal history, referrals, accommodations and GPA are answered from verified memory or by the
  person. Model reasoning is cheap and usually right, but a plausible guess here is a false statement.
- **ADR-029 Reuse scope follows the question.** A general fact about the applicant is reused everywhere; an answer
  about one employer (an agreement, a motivation, a named relative) stays with that employer; a "No" about
  relatives or referrals is general. Loose matching happens only inside a category, and only between answers of
  the same shape.
- **ADR-028 Measure silent errors, not just escalations.** Every entered value of the real dry runs was audited.
  Fewer escalations is not an improvement if a rule fills the wrong thing, and four such fills were found that no
  escalation count could show.
- **ADR-024 Nothing is applied to unless the person chose it.** Scoring never queues by default
  (`matching.auto_queue: false`). Starting, restarting and Discover never create a batch. Autonomous queuing stays
  available as an explicit setting.
- **ADR-025 The extension talks to the backend with a token handed over by native messaging.** Alternatives were
  rejected. Sharing the dashboard cookie fails because extensions cannot read HttpOnly cookies reliably, and it
  would open every endpoint. Pasting the token by hand is worse to use. Opening CORS would widen the attack
  surface. Chrome starts the native host only for the extension ID pinned in its manifest. The token opens two
  endpoints, and the narrow control endpoint has no emergency stop and no settings.
- **ADR-026 launchd, not a menu-bar app.** A LaunchAgent gives start-at-login, crash restart and logs with no new
  runtime. The single-instance flock already existed; `--wait-for-lock` makes a duplicate wait instead of
  crash-looping.
- **ADR-027 The API key moves to the Keychain.** Background services do not read shell profiles. The environment
  variable still wins for development and CI.
- **ADR-001 Async migration over threads.** The synchronous Playwright API is bound to one thread, so
  thread-based concurrency needs one Chromium per worker. The async API shares one browser process across
  isolated contexts, which uses less memory per worker. The form engine is converted mechanically
  (`await` on page calls); the logic is unchanged, and the simulated-portal suite guards against
  regressions.
- **ADR-002 Durable queue before workers.** Concurrency without a durable claim and a submit-intent record
  risks duplicate submissions, so a minimal claim and intent table lands in Phase 1, ahead of Phase 3.

- **ADR-003 Uncertain is a first-class state.** A crash after Submit, or a confirmation the agent can't
  read, does not count as failed (that would invite a retry and a duplicate) and does not count as
  submitted (no evidence). It becomes `submit_uncertain`, and only the user can resolve it.
- **ADR-004 Sync facade kept.** `ApplicationAgent.apply()` wraps `asyncio.run` around a short-lived browser,
  so the CLI, assist mode and the existing tests keep their simple call site.

- **ADR-005 fastembed over sentence-transformers.** It runs the same sentence-transformer models
  (bge-small-en-v1.5) through ONNX Runtime: +170 MB install instead of ~1 GB+ for PyTorch, with comparable
  CPU inference. The spec allows a demonstrably better alternative; the footprint is the demonstration.
- **ADR-006 Route by measured quality, not by assumption.** Eligibility review moved to Haiku only after it
  matched Opus on real postings (see the Phase 2 table). Written answers stay on Opus.
- **ADR-007 Hashing stays for lexical tasks.** KB lookup, option matching and sentence ranking compare short
  strings, where the hashing embedder is instant and its behavior is already tested on live forms.
- **ADR-008 SQLAlchemy Core, not the ORM.** The domain objects are already Pydantic models. Core gives
  dialect-neutral SQL and Alembic without a second object model or session/identity-map semantics.
- **ADR-009 Lifecycle derived from status, not a second source of truth.** `JobStatus` stays the field the
  code acts on. The spec lifecycle is a deterministic mapping plus in-attempt checkpoints, so the two cannot
  drift. The full table is enforced on every write.
- **ADR-010 Baseline migration adopts in place.** The live database is upgraded where it is (create-if-missing
  plus add-column), not exported and re-imported. History before Phase 3 has no transition rows; each job's
  current lifecycle state is backfilled.

- **ADR-011 SSE tails the database; no broker.** The agent already writes every event and transition to the
  database, so the dashboard tails those tables. This works across processes (CLI agent, separate dashboard),
  survives restarts (replay from the database), and needs no Redis or broker. WebSockets weren't needed:
  updates flow one way, and actions are ordinary validated HTTP calls.
- **ADR-012 Events invalidate; queries fetch.** The browser never builds state from events. An event only
  marks queries stale, and the page refetches paged, server-computed data. A missed or duplicated event can't
  corrupt what is shown, and the browser never holds the whole job table.
- **ADR-013 Cookie + custom header, not tokens in JS.** The dashboard is same-origin on localhost. An
  HttpOnly SameSite=Strict cookie plus a required custom header (which a cross-site form cannot send) blocks
  CSRF and keeps the secret away from page scripts.
- **ADR-015 Subcommands, with the old flags translated.** One entry point (`python -m internpilot`, wrapped by
  `run.sh`) with verbs people expect (`start`, `status`, `pause`). Old invocations keep working, so scripts and
  habits from before v2 don't break.
- **ADR-016 OS file lock, not a PID file or heartbeat.** A PID file goes stale on a crash; a heartbeat check
  would refuse a restart for ~30 s after one. `flock` is released by the kernel when the process dies.
- **ADR-017 Lint fixes, not a reformat.** Ruff check is enforced; Ruff format is not, so existing working code
  keeps its layout and diffs stay reviewable.
- **ADR-018 Graceful first signal, immediate second.** Abandoning applications on SIGTERM left work for restart
  recovery and could cut a submission off after Submit. Halting before the next step costs at most one step's
  time; a second signal still exits at once for anyone in a hurry.
- **ADR-019 Early exit only on complete evidence.** The post-submit wait ends early only when both the success
  text and a confirmation number are on the page, so verification sees exactly what it would have after the
  full wait. Pre-submit waits stay fixed: they protect real-portal behaviour the simulator can't reproduce.
- **ADR-020 Adaptive post-upload wait, capped at the old fixed wait.** The wait ends after 500 ms with no request in
  flight and no DOM change, and never takes longer than the 1.5 s it replaced, so no portal gets less time than
  before after its last activity. The Phase 1 relocation fallback stays in place for re-renders that start later.
- **ADR-021 Apply batches reuse the existing queue.** Apply, Apply selected and Apply all move jobs to `queued_auto`
  through the lifecycle state machine (actor `user`) and wake the supervisor. They add no new execution path. Dry
  run, the live gate, daily caps, submit intents, the duplicate preflight and the uncertain-submission lock all
  apply exactly as before. Apply all never includes submitted, uncertain, in-progress or low-match jobs. It
  includes filled dry runs only when live mode is on. The batch is a list of ids in `state.apply_batch`, so
  progress survives restarts.
- **ADR-022 Record where each answer came from.** "Show exactly what the agent entered" needs provenance, so
  `applications.answer_sources` (label → profile | kb | rule | llm) is stored next to `answers`. It is a nullable
  column (migration 0004), and older rows read as empty.
- **ADR-023 Diagnostics are moved, not deleted.** Monitoring, the pipeline and analytics leave the primary UI and
  keep working unchanged under Settings → Diagnostics. Their endpoints and tests stay.
- **ADR-014 Attestations stay out of the editor.** Identity, work authorization and demographic answers can
  be changed only in `data/profile.yaml`, by the person, never by a dashboard form.

## Known issues
- ~~The Anthropic account is out of credit (2026-12-06).~~ Resolved the same day: model calls work again.
- **CI was red from Phase 1 until the Phase 3 follow-up commit, and I did not notice at the time.** Assist
  mode (`human=True`) launches a headed browser on purpose, and the GitHub runner has no display. One test
  (`test_assist_mode_clicks_submit_itself`) failed on both jobs; everything else passed (142 + 1 skipped). The
  suites now run under `xvfb-run`. Local runs were never affected.
- Docker isn't installed on the development machine; the image is built and smoke-tested only in CI (`docker`
  job, from Phase 5 on).
- 45 real jobs paused before the candidate-intelligence change still carry their old open questions; answering
  one answers its equivalents, and a retry re-runs the form with the new resolver.
- `test_assist_mode_clicks_submit_itself` needs a display: a headed Chromium cannot start in the agent's shell
  on the development Mac (the window closes immediately), so it was deselected locally; CI runs it under xvfb.
- Workday forms remain untested past the Cloudflare check (account creation is required and never automated).


## Next steps
**Resume point (2026-12-06, obstacles):** Temporary refusals, slow forms and browser hiccups are handled by the
agent; CAPTCHAs and emailed codes park the filled application, and Verify in the side panel finishes it. Four Ashby
jobs failed earlier by the "no form" misclassification (Etched ×2, illumio, contoro) can be requeued. Not yet
tried on a real portal.

**Resume point (2026-12-06, Outreach):** Recruiter research with verification works on real companies (about
$0.61 and a minute each) and is in the dashboard and the side panel. The service needs a restart to apply
migration 0009 and load the new code. No message has been sent to anyone; the user sends each one from their own
browser.

**Resume point (2026-12-06, Auto Submit):** Auto Submit is built, proven on the simulated portals, and has made
one confirmed real submission (Greenhouse). An Ashby posting paused on an image CAPTCHA and waits in Needs
Attention. `config.yaml` still has `dry_run: true`. Open gaps: the pre-submit check does not catch a stale date
answer, and `assist` passes `submit=False` while `dry_run` is on, so a guided live run needs
`apply(job, submit=True, human=True)`.

**Resume point (2026-12-05):** The audit, repair, Chrome extension and launchd service are done (`extension`
tag). The user still needs to run `scripts/install.sh` and Load Unpacked `extension/dist`, then may authorize one
real test application. `dry_run: true` stays until then.

**Earlier resume point (2026-12-04):** All phases 0–7 are done and tagged (`phase7`: CI run 47455465212, all four jobs
green). The frontend redesign is done (`redesign` tag). Live submission stays off until the user reviews the dry runs, answers the open questions, sets the
operating rules and turns off `dry_run` (see "Going live" in `docs/FINAL_REPORT.md`).

(Older plans below, kept for history.)

Phase 6 (profiling, optimization, resilience):
- Profile a full cycle; fix only measured bottlenecks (candidates: action-center N+1, explorer/analytics on
  PostgreSQL, Chromium CPU accounting in benchmarks, repeated `get_job` reads).
- M4 MacBook Air: CPU, memory and browser-concurrency defaults from measurements (workers 1–8).
- Soak test: agent plus dashboard for an extended run; memory and handle growth.
- Resilience tests: SIGKILL mid-application and restart, SIGTERM, session expiry mid-run, network failure
  (portal down, DNS, timeouts), database restart, dashboard restart.

Phase 7: final benchmark against the Phase 0 baseline, docs, final report.

(Superseded lists kept below for history.)

Old Phase 2 plan:
- local sentence-transformer embeddings with a content-hash cache, keeping the hashing embedder as a
  fallback
- matching accuracy check against labeled real postings
- exact and semantic answer caches
- model routing (a cheaper model for classification, extraction and matching review; Opus only for
  personalized writing)
- per-operation, per-application, per-session token accounting
- the new spec thresholds: 85+ priority, 75–84 auto, 60–74 review, <60 skip

- **2026-12-10, memory and reliability: records + runtime memory gaps.** Records: `CLAUDE.md`, `docs/dev/*`,
  `scripts/check_records.py`, two subagents. Memory: confirmed answers beat inferences; correcting, disabling or
  deleting a saved answer clears generated answers; form text that reads like instructions never becomes verified
  memory; a stale "Date"/start date blocks Submit and is never reused; verification codes are erased after 60 min;
  per-task context budgets with a once-per-task warning. · Files: `db.py`, `agents/resolver.py`,
  `agents/application.py`, `mail/service.py`, `llm.py`, `profile_changes.py`, `scripts/measure_prompts.py`,
  `tests/test_memory_reliability.py` · Tests: see "Tests". · Limits: the gateway's own isolation is the Main
  build session's; LLM accuracy unmeasured (no credit); CI blocked by GitHub billing. · Next: "Next step" above.

- **2026-12-11, main build: invitation-only multi-user beta, deployed.** `159a57c` gateway, tenant caps, shared
  catalog, admin, auth pages; `0e9a270` fixes from the security review (forwarded headers reached agents and would
  have refused every proxied call; admin agent now needs TOTP; held agents get $0 AI; research capped in USD;
  delete waits for the agent; setup link in a 600 file, not logs; gateway non-dumpable). Image runs the gateway
  (catalog supervised by it); first start moved the owner's data to `data/users/<id>/`, secrets re-encrypted to
  the derived key. · Tests: gateway+tenant 45 passed; staged tree alone 100 passed (gateway, tenant, dashboard,
  cloud, cli); vitest 39; ruff, mypy clean; pip-audit and npm audit 0; secret grep clean. Staging on the server
  with a copy of real data: migration, setup, TOTP sign-in, owner agent through gateway (4,531 listings, profile),
  secrets and private.enc open. Live: health OK, `/api/*` 401 signed out, headers, cross-site POST 403; new backup
  covers gateway.db + account dbs. Full suite last run before the fixes: 424 passed, 1 timeout
  (`test_legacy_demo_runs`, passes alone). CI not run (Actions billing). · Limits: agents share one OS user and
  Chromium is unsandboxed (docs/BETA.md); the extension talks to the local agent, not the beta server; no SMTP.
  · Next: "Next step" 1.

- **2026-12-11, logos and discovery: Microsoft gap, search scope, verified logos.** Root cause: Microsoft's careers
  site is Eightfold (no reader), search required the whole phrase in one field, generic links merged roles. ·
  `1b2860d` Eightfold reader + seeding, posting-specific URL dedupe + repair, `clean_company`, search scope in
  Explore, logos from verified domains only; `1172f16` non-US ISO codes; `a2349b0` brand TLDs, trailing-only legal
  words in logo keys. · Measured on a data copy: Microsoft 68/68 US internships; one pass 350 boards, 775 new;
  logo sample 9 → 39 of 60; details in DEVELOPMENT_PROGRESS.md. · Limits: first logo pass takes hours (Wikimedia);
  AMD and Meta have no postings (Workday / not listed); stored postings need `internpilot recheck` for the location
  fix. · Next: deploy (see "Next step").

- **2026-12-11, discovery + matching: universal engineering upgrade.** Root causes: SpaceX Summer 2027 postings were marked duplicates of the Spring ones (`norm_title` drops terms) and the Spring ones rejected on term; every account got the owner's computer-engineering interests and a global off-target cap; GPA took the max over all schools; unknown clearance counted as no. · Classifier, term-aware dedupe, official readers, directory, scheduler/ETags, field-neutral matcher, Companies page, admin › Discovery, Workday guard, migration 0012. · Tests and benchmark: see "Tests". · Limits: most large industrial/pharma/energy employers are unsupported (KNOWN_ISSUES); during directory building one page fetch was redirected to a Workday host (429, nothing read), now refused in code. · Next: watch admin › Discovery after deploy.

- **2026-12-12, homepage: public front door for the beta.** `/` for signed-out visitors (hero with a product preview
  drawn from the app's components and fictional employers, how it works, capabilities, every discipline, what stays
  in the person's hands, closing CTA); sign-in, invitation, request-access and reset pages share its frame;
  `/welcome` for signed-in readers; request access gains a field choice and a bot trap. · `web/src/gateway/Home.tsx`,
  `web/src/gateway/PublicChrome.tsx`. · Checked in a browser at 375, 1024 and 1440 wide. · Limits: no testimonials
  or customer logos (none exist). · Next: owner creates the admin and approves invitations.

- **2026-12-12, Codex migration.** Shared instructions in `AGENTS.md`, two project roles under
  .codex/agents, validated by `scripts/check_records.py`. Parallel edits use separate worktrees.
  No runtime or deployment changes. See Tests and Next step above.

- **2026-12-12, beta security.** Session-bound enrollment, atomic waitlist decisions, validated tenant
  limits, shared spending admission and constrained child environments. See Tests and Next step.
  Security review found residual shared-UID and browser risks. Production unchanged.

Older test results moved from STATE.md (2026-12-13):
- 2026-12-10, before this checkpoint: 153 passed in the memory, profile, mail, LLM and worker files (targeted run).
- 2026-12-10, after (memory checkpoint, local): 458 passed, 2 skipped, excluding `tests/test_logos.py` (fails only
  on the Logos session's uncommitted `logos.py`) and the uncommitted gateway tests; with them included and `-x`,
  300 passed before the logos stop. ruff clean; mypy errors only in the uncommitted `internpilot/gateway/`.
- 2026-12-11, clean export of `main` at `35145fb` (gateway + memory work, no uncommitted files): 499 passed,
  4 skipped, 1 deselected (`test_assist_mode_clicks_submit_itself`, display); ruff and mypy clean. CI could not
  run (GitHub billing).
- 2026-12-11, clean export of `main` at `1172f16` (discovery, logos, location fix): 516 passed, 4 skipped,
  1 deselected; ruff, mypy, vitest 39, extension 18 clean. `a2349b0` after it: logos, dashboard, discovery and
  extension tests 65 passed. CI could not run (GitHub billing).

- **2026-12-12, public design and beta release.** Follow one fictional application to a student decision.
  Design brief in REQUIREMENTS.md. Closed beta routes and gateway outage handling corrected. See Tests and Next step.
  No manual production smoke test by agent, no real invitations or applications.

Older test results moved from STATE.md (2026-12-13, second batch):
- 2026-12-12, beta readiness at `ffd6264`. Backend selection 134 passed, one live lookup skipped,
  one dashboard batch test excluded after macOS blocked Chromium startup. Two-account journey passed
  with INTERNPILOT_TEST_TEXT_ONLY=1 (simulated page, real form filler, gateway and loopback dashboards).
  Web 43 passed, build and typecheck passed. Ruff and mypy passed. No live sends or paid calls.
- 2026-12-12, Codex migration. Gateway, tenant catalog, discovery engine, matching, logos and memory reliability
  had 160 passes plus five blocked loopback binds. All five passed on rerun with network access.
  Record check, Ruff and mypy on the checker passed. Full suite not repeated.
- 2026-12-12, `c1d4c21` + homepage: backend suite all passing except two local flakes that pass on rerun
  (`test_cloud.py` assist tab under load; `test_resilience.py` SIGKILL, KNOWN_ISSUES; one run segfaulted in its
  teardown race and the rest was run separately: 42 passed). ruff, mypy clean; web 42 passed; gateway 37 passed.

- **2026-12-12, Claude Code: original visual identity + shared memory.** Owner asked to drop the recognizable
  Claude-generated look and keep one memory for both tools. · Flight-deck identity across tokens, homepage, account
  pages, app controls, favicon and marks (048); `AGENTS.md` names both tools, `.claude/agents/` wrap the Codex roles
  and `check_records.py` verifies them. · Tests above. · Limits: extension not restyled. · Next: unchanged.

### 2026-12-13 — Chart Your Course, 8637f6704ec2
- Inspected a14d260b103b, then captured the newer 999185c5bca7 release before integration. Preserved ongoing worktrees.
  The clean release gate passed (docs/benchmarks/release-gate-8637f6704ec2.txt). GitHub CI 49173794807 failed
  before starting jobs due to billing. Existing deploy.sh backed up and released 8637f6704ec2, health green,
  schema unchanged. Public JS index-CC-iuRSf.js matched the image. Verified canonical, HEAD, social tags, noindex,
  robots, sitemap and byte-identical 1200×630 og.jpg. Network-disabled image metadata + synthetic journey 10 passed.
- Playwright Chromium viewport widths 320/390/768/1024/1440/2560, scroll frame timing via requestAnimationFrame
  without video capture, 2 intervals over 25 ms in 1010 samples. Desktop four phases, manual mobile steps, project
  switch, keyboard FAQ, pointer drift, wake fade and motion preference changes verified. Local axe clean on four
  public pages. Impeccable browser attachment rejected, used Playwright for visuals. Independent Impeccable + Emil
  critique led to reverse banking, tail fade, faster direct feedback and narrow layout changes.
- Figma MCP created the editable study linked in DESIGN.md. Codex resume verified at configuration level only.
  No live user journey, real application, email or invite. Extension tested by harness only.

- **2026-12-12, Claude Code: extension in the flight-deck identity.** Popup, side panel and Outreach match the
  dashboard (048): navy, Archivo + Inter bundled (Instrument Serif removed), flat orange only on the primary action,
  amber focus/progress, squared radii, hairlines; icons re-rendered from `docs/brand/app-icon.svg`; palette badge
  colours with explicit text colour. Fixed the "Queued" status label styled as a button (`.accent` clash). ·
  `extension/static/`, `extension/src/logic.ts` · Tests above. · Limits: not loaded in real Chrome (harness only);
  branch not merged or pushed. · Next: owner review, merge.

### 2026-12-13 · Departures / 27 · 180f0a64b2d2
- Preserved the three Figma compositions and research in docs/dev/DEPARTURES.md. Selected the poster with an interactive fictional timetable. Saved roles are scoped to a user in the current tab and clear on reload/sign-out. Only verified non-dry submissions can produce a receipt.
- Local Chromium production traces, MacBook Air, synthetic gateway, one run per speed before/after. LCP 348 → 208 ms, CLS 0.000368 → 0, maximum observed interaction duration 152 → 48 ms, long-task time over 50 ms 125 → 0 ms, layout count 291 → 47. At 4× CPU slowdown LCP 276 → 252 ms, interaction 56 → 48 ms, blocking 52 → 15 ms, scroll ~60 fps. These are laboratory samples, not field INP. The first redesign had 564 ms LCP. Removed the second loading fallback and preloaded fonts. Initial JS 365,667 → 351,476 bytes, plus ~137 kB optional public animation JS before compression.
- React production profiler at 4× with 1,200 synthetic roles, pages of 200. Cumulative render time for eight keystrokes 39.7 → 8.3 ms, 1.8 s scroll 477 → 100.2 ms. Page-two search requests 2 → 1. Corrected a missing notes array in the external profiling fixture and repeated it.
- Playwright Chromium/WebKit public widths 320/375/768/1024/1440/1920, reduced motion, step changes, keyboard and zoom. Synthetic workspace 16 states × five Chromium widths and two WebKit widths with a temporary database and simulated login. Wait for native dialog focus restoration before shortcut tests. No axe WCAG A/AA violations reported on Chromium workspace screens or sampled homepages. Safari automation disabled. Extension tested by harness only.
- Clean archive gate 628 backend passed, 6 skipped, one display test excluded, 74 web and 19 extension passed. Linux image with networking disabled 75 targeted tests passed. CI 49179554240 blocked before execution by GitHub billing. No real applications, invitations or recruiter messages.
- Released after a fresh backup retry. Server healthy, schema unchanged. Live module index-CPo0U-Cj.js matched container, canonical, OG bytes, HEAD, sitemap, robots and private noindex passed. Chromium and WebKit reached all six story states and disabled smoothing for reduced motion. Owner retains the production account smoke test.

- **2026-12-13, Claude Code: production excellence and launch readiness.** Tenant isolation (Landlock, private
  confined displays, subreaper launcher, no-follow file ops), Admin › Health with alerts, memory-admitted capacity
  and crash backoff, interruptible scoring, catalog index kept for sandboxed agents, backup status/restore drill/
  off-server copy, release gate script, CI path filters; new-student UX fixes (merged from a walkthrough worktree);
  independent security review: 7 findings fixed. · `internpilot/sandbox.py`, `gateway/{cells,display,health}.py`,
  `deploy/`, `scripts/{isolation_check,gateway_soak,restore_check,release_gate,pull_backups}`, `web/src/gateway/Admin.tsx`.
  · Tests above. · Limits: not deployed (permission refused); restore drill not yet run in production; agents touch
  `agents/matching.py`/`supervisor.py` (shutdown flag only). · Next: step 0.

### 2026-12-13 · Company arc and private map · checkpoint
- 5f9fb8a implements both Pinterest studies, ten credited company photos, indigo theme, new social preview, wave, / map for signed-in users, /explore, local city lookup and animated selection. See DESIGN.md. No real submissions or production accounts used.
- Screens and recording under outputs/Company-arc in the original Codex session. work/pin contains Playwright checks, synthetic mapqa.py and video harness, reference and image attribution research, live.py and motion.py. Chromium and WebKit public widths 320, 375, 768, 860, 1024, 1440, 1920. Synthetic login, 9 submitted records, clustered pins, receipt, saved roles, dry run and attention journey passed at 5 Chromium widths and 2 WebKit widths. No reported axe violations on sampled pages.
- bccdaa6 fixes fake Gmail teardown racing the first sync. Two tests repeated six times and all 10 Gmail tests passed. Runtime mail unchanged. Web 78 and extension 19 passed, network-disabled Linux image bccdaa6373dc passed 86 tests. Clean gate attempt 2 stopped at the simulated headed test after 554 passed. Gate selected the wrong module for its documented display exclusion. Corrected the path and restarted. Check docs/benchmarks/release-gate-bccdaa6373dc.txt when complete. Preserve the separate display test result. No deployment yet.

### 2026-12-13 · 056 released
- Production bccdaa6373dc after encrypted backup, healthy, schema 0012_discovery_quality, previous 180f0a64b2d2. Main 1415bf0 adds only handoff and runner changes. GitHub Actions 49195848252 blocked before jobs by billing.
- Clean bccdaa6373dc archive with the corrected runner: 628 backend passed, 6 skipped, one display test deselected. Simulated assist test passed separately (11.6 s) in the same Linux image under xvfb-run, Docker --init and networking disabled. Linux targeted suite 86 passed. Web 78, extension 19, build, types and lint passed.
- Live index-CnSjmtJH.js matched deployed bundle. All ten photos, credits, social image bytes, canonical, robots, sitemap, privacy indexing and HEAD verified. Chromium and WebKit board jump, status flip, stages, reduced motion and zoom checks passed. Signed-in checks synthetic only. Owner retains manual production smoke test.

### 2026-12-13 · 057 · globe and orbital homepage
18b36fbb29c5 on codex/globe-orbit. Tests and source checkpointed. See docs/dev/DESIGN.md. Local work/spin stores browser verification and recording scripts. Synthetic login with nine submissions including two co-located jobs. Chromium and WebKit 1440 and 375 passed drag, focus, city list, flight path, tap, rotation and reduced motion. Chromium touch drag 375 and 768 passed without page movement. No real account actions.

- Released d2b54c7f0c5a. Monochrome homepage, Schibsted Grotesk and Instrument Sans, ten local SVG employer marks and scroll-driven depth sequence. Removed hover-pause that stalled the wheel under stationary pointers. Recording revealed Earth bleeding over the board, now clipped to the introduction.
- Clean gate 78945e7201ea covered identical backend and extension (628 passed, 6 skipped, one display exclusion, extension 19). Final web-only follow-up plus records, clean export typecheck, 81 tests and build passed. Final Linux image 12 passed offline, including the excluded simulated assist under Xvfb. Actions billing still blocked on main run 49200522438.
- Chromium and WebKit locally 320, 375, 768, 1024, 1440 and 1920 widths. axe returned no violations at 375 and 1440 locally. Production CSP blocks inline axe injection as intended. Live index-C2NL104P.js, metadata and OG verified, stationary pointer over moving wheel checked at 375 and 1440. No real account actions. Owner retains manual production smoke.
- Live Chromium and WebKit at 375 and 1440 passed image loads, wheel playback, pause, resume, scroll transitions, board interaction, overflow and reduced motion.

### Archived handoff
- **2026-12-13, Claude Code: design refinement + auto-continuation.** Owner asked for refinement (not redesign),
  link previews and automatic resume after usage limits. · See 049 and `docs/dev/DESIGN.md`; branch
  claude/design-refinement (its own worktree beside the main checkout), continuation commit already on
  main (pushed). · Tests above. · Limits: scheduled backstop needs the owner to create it
  (`scripts/autocontinue-backstop.md`; the agent's attempt was refused); the watchdog dies with its session process.
  Merged to main (pushed), deployed; production crawler check passed. 60 fps (p95 16.8 ms) on home and
  dashboard. · Next: owner creates the backstop task; first real usage-limit resume to be recorded here.

### 2026-12-13 · 058 · Public flight demonstration
- Released e231573b02a6 with a shorter headline, 26 different local company marks, color globe with pointer rotation and a looping flight, split-flap sample board, and particle aircraft for the six application steps. Details in docs/dev/DESIGN.md. No private map, provider, email, onboarding or backend changes.
- Clean web export passed typecheck, 82 tests and production build. Offline Linux image passed 12 checks. Chromium and WebKit passed 320/375/768/1024/1440/1920 widths including pause, keyboard rotation and reset, board and walkthrough, and reduced motion. Verified pointer rotation in both engines, touch drag without document movement at 320/375/768 in Chromium, and zero axe violations at 375/1440 in both locally. Actions remains billing blocked. Owner retains manual authenticated smoke.
- Live index-Bpaxc3E_.js matches healthy release. Verified metadata and indexing, public demo in Chromium and WebKit at 1440 and 375, including touch drag at 375 in Chromium.

### Archived handoff
- **2026-12-13, Codex: Chart Your Course.** Public flight, interactive student journey, new mark across surfaces.
  See DESIGN.md. Web 67, extension 19, gateway/metadata/journey 49 passed. Six Playwright widths, axe clean on
  home/login/join/waitlist. No authenticated production smoke. Next: owner checks above.

### 2026-12-13 · 059 · Dashboard and departures
- Released 3c9cd4ba90d0, schema unchanged. Shared Earth, employer pins, neutral theme and virtualized Explore flip board. Public company list, scroll path, dawn transition and six aircraft views. Fixed track overflow when switching to reduced motion.
- Web typecheck/build, 82 tests and 12 offline Linux tests passed. Chromium/WebKit synthetic map and Explore at 1440 and 375, nine submissions, co-location, rotation, simulated discovery completion, job sheet, reduced motion. No real accounts or applications. Two local 1440px Chromium rAF samples improved the departure closeup from 53–54 to 59 fps, p95 frame time 33.3–33.4 to 16.8 ms.
- Live public board, six views, replay and motion preference switch passed Chromium/WebKit at 1440 and 375. CI 49206883110 blocked by billing.

- **2026-12-13, Codex: Departures / 27.** UI and identity, opportunity index and performance, ticket, responsive
  and keyboard checks. Web 74, extension 19, metadata + beta journey 10 passed. Safari driver disabled, tested
  Playwright WebKit. See DEPARTURES.md and DEVELOPMENT_PROGRESS.md. No production submissions.

## 060 · Application board and recruiter directory · 2026-12-13
fed889ce6447. Applications shares Explore's flaps and company marks. Explore shortens displayed locations. Outreach opens on People, with no research on load. Six selectable flight log entries replace the homepage slideshow. Verified the production web build, typecheck, 91 web tests and synthetic desktop/mobile navigation, filters, refresh, globe and recruiter links. No live contact or submission.
Released healthy. All 12 targeted Linux tests passed. Public flight log passed Chromium and WebKit at 375 and 1440px with six distinct keyboard-selected views. GitHub Actions still blocked by billing.

- **2026-12-13, Codex: Company arc + application map (056).** See DESIGN.md and DEVELOPMENT_PROGRESS.md.
  Web 78, extension 19, Linux image 86 passed. Fixed test teardown race. Deployed and verified.

## 061 · Attention and motion · 2026-12-13
d17391ca1e59. Answer in place, retry a specific role, and invalidate stale board caches. Authentication and human checks stay in the existing verification session. Numeric attention badge, Inconsolata zero, reduced-motion-aware transitions. No real applications or emails. Web build, typecheck, 92 tests, synthetic answer flow at 320/375/1440px and public six-view walkthrough at 375/1440px passed.

a72f507253a9 adds submitted companies without changing message groups, restores search links on empty research and exposes retry notes. People can save a manual LinkedIn profile with draft=false. Simulated desktop/mobile contact save passed. No real recruiter lookup, draft or message. Owner can check live source availability in Outreach.
Released a72f507253a9 healthy. Linux 35 passed and one opt-in live test skipped. Live public walkthrough passed Chromium and WebKit at 375 and 1440px. GitHub Actions remains billing-blocked.

- **2026-12-13, Codex: Globe and orbital homepage (057).** See DESIGN.md and DEVELOPMENT_PROGRESS.md.
  MapHome, Home, motion, styles and brand assets. Synthetic desktop and mobile passed. Released and healthy.

## 062 · Automatic recruiter discovery, external receipts, sign-in and walkthrough · 2026-12-13
- Automatic research runs in an active dashboard cell. One submitted company per pass, skip stored profiles, no extra paid sources, drafting or messaging. Total AI and research allowances both apply. Per-account toggle and host owner default.
- The map reads linked and external confirmations separately. Never fabricate submission events or headquarters pins. Owner-authorized history checks up to 200 candidates from 365 days of Gmail. No cursor changes, mail actions or model classification. Owner-only environment settings are described in docs/BETA.md.
- Device passkey setup requires an authenticated session and password. A virtual authenticator verified admin registration, sign-out and fresh sign-in. Provider binding tested with stub identity only. No new registrations via social login.
- Walkthrough uses six keyboard controls and an animated airfoil. Verified Chromium and WebKit 375/1440. Local web 93 and Python 134 passed with one live Hunter skip.
Receipt parsing follow-up 9031062 handles corporate suffixes, employer addresses in ATS sender names and role-first subjects. Verified against a read-only projection. Keep sensitive personal records out of logs and examples.
Release 9031062fea04 healthy. Linux image 107 passed, one opt-in live Hunter skip. Unauthenticated mail projection returned 401. Owner-only one-time receipt import completed and its host flag was removed. Research stayed under both caps. GitHub Actions remains billing-blocked.

- **2026-12-13, Codex: Flight demo (058).** Home, World, FlightDemo, Airliner and departures motion.
  Globe drag, split-flap demo and six-stage plane walkthrough deployed. Public demo only. Next: owner smoke.

## 063 · 2026-12-14 · Google sign-in and airliner
7c72ff2 and 7d55ee9 released after Linux image checks. Six locally rendered WebP views replace the dot canvas. Google uses signed issuer/subject bindings, single-use confirmation, exact current password on first link and a second factor on protected accounts. Tested synthetic signed tokens, replay, wrong credentials, issuer, audience, nonce, account restrictions, unlinking and autofill. Server lacks dedicated login credentials. No mailbox changes or real Google sign-in. See docs/BETA.md for activation.
Public release passed six distinct loaded aircraft views and keyboard selection without horizontal overflow in Chromium and WebKit at 375 and 1440 pixels.

- **2026-12-13, Codex: Dashboard and flight sequence (059).** See DESIGN.md and DEVELOPMENT_PROGRESS.md.
  Shared Earth renderer, employer pins, Explore flap refresh and curved public route. Owner retains signed-in smoke.

## 064 · 2026-12-14 · Google pairing and flight trip
Dedicated OAuth web client. Production redirect reached Google’s HTTPS login page with openid and email only. Chromium and WebKit verified public Google-first UI and synthetic owner link, logout, remembered sign-in and admin access. No live account login by agent. Owner password reset invalidates the opt-in. Revoking sessions clears browser trust. Linux 109 passed with one opt-in Hunter skip on be61611. Clean web build and 93 tests passed. Six licensed photographs follow the walkthrough. Normal and reduced-motion swipe behavior verified in Chromium.

Public 9be23c0 passed desktop and phone checks in Chromium and WebKit. Clean suite 639 passed and 6 skipped. Ran dashboard and mail browser tests separately with built assets. Updated navigation to start on the map, use accessible checkbox names for split-flap search, select the Submitted button, and locate the verification control by job. All four passed on synthetic portals and mocked mail. Live signed-in navigation checked eight dashboard sections plus admin. Branded HTTPS redirect validated including deep links and POST refusal. App image remains 9be23c0.

- **2026-12-13, Codex: Application board and recruiter directory (060).** See DESIGN.md and DEVELOPMENT_PROGRESS.md.
  Updated signed-in surfaces and public walkthrough. Synthetic checks only for private pages. Owner retains signed-in smoke.

- **2026-12-13, Codex: Inline fixes, motion and recruiter discovery (061).** See DESIGN.md and DEVELOPMENT_PROGRESS.md.
  Attention rows, slashed zeros, motion and People search links. Owner retains signed-in smoke.

- **2026-12-13, Codex: Discovery, receipts, sign-in and walkthrough (062).** See DEVELOPMENT_PROGRESS.md.
  Owner-authorized research and history only. Provider buttons require credentials. Retain recovery until a real passkey works.

- **2026-12-14, Codex: Google sign-in and airliner (063).** Live 7d55ee9. See docs/BETA.md and DESIGN.md.
  Web OAuth activation completed in 064.

## 069 · 2026-12-15 · Verification on the dashboard

Moved from STATE.md:

- **2026-12-14, Codex: Google owner pairing and photo journey (064).** See docs/BETA.md and DESIGN.md.
  Verified Google redirect and signed-in UI. Optional branded shortcut redirects to the canonical host. See docs/BETA.md.

Codex built the dialog, screencast offer and observe-only after-Submit wait (uncommitted at its usage limit). Claude Code finished it: a solved checkbox stays visible, so a filled answer token (after the person clicked or typed in the viewer) counts as done; every exit from the on-form handoff that is not provably unsent records an uncertain intent (security review finding 1, a possible duplicate submission); hosts known to answer Submit with a check hold the prompt slot before the click but show the form only after it (findings 2 and its follow-up); the minimized dialog keeps the viewer connected (it used to drop after 45 s). Full backend 662 passed, 4 skipped.

- **2026-12-14, Codex: Reversible drafts and queue protection (065).** c04046b. See decision 065.
  Clearing only filters Applications. Re-scoring no longer overwrites newer status changes. No queued requests replayed.

- **2026-12-14, Codex: Production domain (066).** https://internpilot.dev on the existing release. See docs/BETA.md.
  Preserved old Google callback. New hostname requires fresh sign-in. No mailbox changes.

## 067 handoff (moved from STATE.md 2026-12-16)
## Moved from docs/dev/STATE.md (2026-12-16, cost platform checkpoint)
- 2026-12-13, d651a8f. Local web 93, targeted Python 134 passed and one live Hunter skipped. Chromium virtual passkey registration and login, email map editing and six stages in Chromium/WebKit.
- 2026-12-13, live a72f507253a9. Web 93, Linux 35 passed, one live Hunter test skipped. Synthetic People saved a profile without drafting.
- 2026-12-13, d17391ca1e59. Web 92 passed. Synthetic answer/save and mocked waitlist failure + success in Chromium and WebKit. Normal and reduced-motion sample submissions in Chromium.
- 2026-12-13, live fed889ce6447. Web 91 and Linux 12 passed. Synthetic Applications at 320–1440px, map, Explore refresh, attention filter and People at 375/1440px.
- 2026-12-13, live 3c9cd4ba90d0. Web 82, Linux 12 passed. Chromium and WebKit synthetic dashboard and refresh checks passed.
- 2026-12-13, live e231573b02a6. Public web only. Clean web 82 passed plus typecheck and build, Linux 12 passed.
  Chromium and WebKit at six widths. See DEVELOPMENT_PROGRESS.md for interaction checks and CI billing.
- 2026-12-13, live d2b54c7f0c5a. Gate 78945e7201ea on identical backend and extension, 628 passed, 6 skipped,
  one excluded (passed under Xvfb), extension 19. Final web 81, Linux 12. CI 49200522438 billing blocked.
- 2026-12-13, live bccdaa6373dc. Clean gate 628 backend passed, 6 skipped, 1 deselected (passed separately with Xvfb).
  Web 78, extension 19, isolated Linux 86 passed. Live assets, metadata and motion verified. CI 49195848252 billing blocked.
- 2026-12-13, live 180f0a64b2d2. Clean gate 628 backend passed, 6 skipped, 1 excluded, web 74, extension 19.
  Linux image 75 passed. Live public assets, motion, metadata verified. CI 49179554240 blocked by billing.
- 2026-12-13, 8637f6704ec2. Clean gate 628 backend passed, 6 skipped, 1 excluded, web 67, extension 19. Live
  320–2560px 58.8–60 fps, p95 ≤16.8ms in headless Chromium. CI 49173794807 blocked by billing. See DEVELOPMENT_PROGRESS.md.
- 2026-12-13, live `999185c`: restore drill passed (10 s, schema at head, 1/1 secrets decrypt, network off); isolation
  check in the app container 20/20; live agent, catalog and Xvfb run under `landlock-11`.
- 2026-12-13, `ea53988` design refinement. Web 51 passed (2 new status tests), typecheck and build; gateway 39 +
  9 new metadata tests; autocontinue 5. Local Chromium on synthetic data (example profile, fake companies): 11 pages
  × 375/768/1440/2560: no sideways scroll or clipped columns (before: nav overflow and clipped tables at 768),
  CLS max 0.019, axe-core 4.10.3 zero WCAG A/AA violations at 375 and 1440 (before: 2). Crawler fetch without a
  cookie: OG/Twitter tags, `/og.jpg` 81 KB image/jpeg, robots.txt. Not done: FPS trace, real-limit resume test.
- 2026-12-13, `104de21` application reliability. `scripts/benchmark_applications.py` (8 synthetic candidates across
  computer, mechanical, electrical MS, civil transfer, chemical, aerospace, freshman, biomedical × Greenhouse, Lever,
  Ashby, SmartRecruiters; no model; values read back from the page), before = `d0b31b6` code, same harness:
  first-pass field accuracy 0.780 → 0.940 (final round 0.78 → 1.00), silent wrong fills 4 → 0, unnecessary asks
  14 → 0 (intervention rate 0.30 → 0), completion after the person's answers 75% → 100% (SmartRecruiters 0/8 →
  8/8), questions per application 1.47 → 1.34, latency median 15.2 → 14.6 s, p95 24.1 → 19.7 s; recovery cases
  15/15 both; duplicate submissions 0. Results in `docs/benchmarks/applications-{before,after}.json`. Targeted
  backend 166 passed (portals, dashboard, memory, profile, new file), web 50, ruff and mypy clean. Full suite on a
  clean export of `104de21`: 594 passed, 4 skipped, 1 deselected (display test). CI not run (GitHub billing).
- 2026-12-13, launch readiness. Gate on `4fe7461`: backend 600 passed, web 63, extension 19; resilience+workers+lifecycle
  48. Production image: isolation 20/20. Soaks (`docs/benchmarks/gateway-soak-*`): 0 leaks, crash recovery 6.3 s,
  restart 6.2 s, stop 2.1 s, peak agent 212 MB.
- 2026-12-12, `52f0008` extension identity. Extension 19 passed (new badge-contrast test). Popup at 320px and
  side panel at 360x860 rendered in local Chromium from `extension/dist` with a stubbed chrome API and synthetic
  data (Explore, Auto Submit on, Outreach): no page errors, Archivo and Inter loaded, every visible text AA (lowest 5.17:1).
- 2026-12-12, `a70a554` identity. Web 49 passed, typecheck and build; gateway 39 passed. Local Chromium at
  1440/768/375 (no overflow at 375), homepage, account pages and the app (Explore, drawer, My Profile) on sample
  data. axe-core 4.10.3: zero WCAG A/AA violations on home/login/join/waitlist at 1280px.
- 2026-12-12, release. Two formerly blocked Chromium tests passed on macOS. Linux ce322cb image with
  network disabled and no production mounts passed 66 tests including Chromium journey and batch apply.
  Final dd26a4e image passed 5 targeted tests including the real browser journey. Both releases passed
  built-in health checks after pre-deploy backups. Frontend passed 49 tests, typecheck and build. Local Chromium checked 1440/768/390/320 widths,
  six profiles × four stages each. axe-core 4.10.3 reported zero violations on home/login/join/waitlist
  at 1280px. Production preview subresources transferred 311,448 bytes with mocked gateway responses.
- 2026-12-11, universal engineering upgrade: `scripts/benchmark_matching.py` (15 synthetic profiles in
  `profiles/benchmark/`, 190 postings, labels by a separate reviewer who never saw the scorer; no AI calls),
  old → new means. Held-out 71: NDCG@10 0.30 → 0.76, P@10 0.34 → 0.62, R@20 0.55 → 0.87, core postings shown
  0.23 → 0.81, false exclusions 16% → 0%, eligibility accuracy 0.79 → 0.95. Dev 119: NDCG 0.36 → 0.75, false
  exclusions 30% → 0.1%. 51 ms/posting, deterministic. Owner labels (`eval_matching.py`, 110): AUC 0.939 → 0.964,
  NDCG 0.976 → 0.973 (semantic variant 0.981).
- **2026-12-15, Codex: Google workspace, application recovery and HQ estimates (067).** See docs/BETA.md.
  No automated challenge solving. Review repository access before sharing links. Map estimates never feed application answers.

## 068 handoff (moved from STATE.md 2026-12-16)
- **2026-12-15, Codex: Needs Attention and Profile (068).** fd1e8fd + 79beccf. Gateway stream, cell memory, session handoff and answer reuse. See decision 068.
  Verify the next owner-initiated window after refresh. No live employer retry or challenge completion during testing.

## 069 handoff (moved from STATE.md 2026-12-17)
- **2026-12-15, Claude Code: Verification on the dashboard (069), finishing Codex's handoff.** An authorized application
  shows its check in a dashboard dialog; the person completes it and the same application submits once. Added: solved-token
  detection, uncertain intent on every unproven exit, reserved slot for known-challenge hosts, viewer stays connected when
  minimized. Security review: 3 findings fixed. Live 59dd5ca. Limits: synthetic portals only. Next: one real authorized run.


- **2026-12-16, Codex: Application writing (070).** Live 13dfa7a, health and file hashes verified. Shared evidence, exact changes and local draft comparisons. Writing tests use synthetic profiles and stub inference. No real applications.

## Handoffs moved from STATE.md (2026-12-30)

- **2026-12-16, Claude Code: AI cost platform (072).** Provider-neutral inference (`internpilot/inference/`), tiered router, reserved budgets (in process and gateway R, S and U), migration 0013, plans, `internpilot/costs.py` + admin Costs tab, essays on the router with core answers, `scripts/benchmark_models.py`. Baseline (real local DB, Dec 1–16): $3.23 over 254 calls, 85% of routine operations without a model, $0.0141 AI per completed application. Limits: no credit, so tier pass rates are assumptions; form-plan agent not built (resolve was 0.2% of spend). Next: merge, deploy on a yes, paid benchmark within an approved budget.
- **2026-12-16, Claude Code: Essays write themselves (071).** `internpilot/agents/writing/` wired into forms, recovery, supervisor and Needs Attention (Written by AI). Private-copy backlog: 6 open essays → 5 written locally, 1 to the person; Needs Attention 11 → 10 items. Security review: 6 findings fixed (posting tools bound to employer clauses, built ≠ led, authorization withdrawn whenever AI answers are recorded, sanitized company/title, stale answers reopen, side-effect-free preview). Limits: no credit, so no model output measured. Next: merge, ask to deploy, model benchmark.
- **2026-12-16, Claude Code: startup directive, first slice (073–075).** Referrals tab (exact employer match; referrer fields never the candidate's), Daily Flight Report, cost platform merged (57e82e9), Stripe test-mode billing + Economy/Business/First Class plans (live keys refused), `docs/startup/`. Security review: 6 findings fixed (f0b07a4). Plugins enabled in `.claude/settings.json`. Not done: deploy, model benchmarks (no credit), résumé tailoring. Next: deploy with owner, Stripe test account + prices, tailoring.
- **2026-12-29, Codex: publication and access controls (080–081).** Standing answers, owner key separation, burst controls, cookie removal, privacy notice and deployment workflow guards. Targeted Python tests passed (134 plus 3 cookie checks with overlap), 107 web tests, Ruff, mypy and frontend build passed. Verified privacy and sign-out on desktop and mobile in an isolated local gateway. No paid requests or real submissions.
- **2026-12-23, Claude Code: per-answer confidence (082), shadow.** Scoring module, evidence from every answer source, Submit gate, "Check this" cards, off/enforce benchmark with held-out cases. Files: `internpilot/agents/confidence.py`, `sim_portal/hard_cases.py`, `docs/benchmarks/confidence.md`. Security review of the submission path: 2 findings fixed (a scoring error could cost a fill; a dismissed check kept its proposed answer). Limits: synthetic data only, no model call made. Next: shadow on real dry runs, then decide on enforce.
- **2026-12-17, Claude Code: audit at 1b13e65, working features (076–079).** Credits and one-time trial; OpenAI/Gemini for managed agents and provider-neutral research; résumé tailoring with coverage, PDF/DOCX and versions (attachment hash-checked); outcomes feedback loop; live timeline; opt-in daily email; background runs free their slot (measured: 27 s work held 15 min). Files: `internpilot/{tailoring,gateway/digest,dashboard/outcomes}.py`, `docs/startup/CAPACITY.md`. Tests above. Limits: no paid model run or benchmark (no approved budget), OpenAI/Gemini against mocks, capacity is a model from one account's data. Next: deploy, owner items.
- **2026-12-30, Claude Code: AI credit restored; goal sentences in essays.** Owner added Anthropic credit (test calls to Haiku and Opus succeeded; the live agent resumed model calls by itself). The first live essay had all three tiers rejected for naming the program in the question. `internpilot/agents/writing/verify.py` now lets a sentence that is only about what the applicant wants to learn use the question's and posting's terms; any reference to past experience still gets the full check. Tests: 298 passed, 1 skipped across essay-related files; ruff and mypy clean; full suite not run. Limits: not deployed, not run against a real model, no independent review of the loosened check. Next: security review, then release. Live Gmail needs the owner to reconnect.

- **2026-12-30, Claude Code: cancel an application before it submits (084).** `POST /api/apply/cancel` (ids, or `batch: true`) and `/api/ext/apply/cancel`; attempt status `cancelled`; Skip on a form being filled now stops it. Files: `internpilot/db.py`, `internpilot/agents/application.py`, `internpilot/core/worker_pool.py`, `internpilot/dashboard/{app,queries,stops}.py`, `web/src/{App,pages/Explore,pages/Applications}.tsx`, `extension/src/`. Checked in a browser on simulated portals in dry run, at 1360 and 375 px. Limits: with the agent paused after a crash, a cancelled form shows Cancelling until it resumes; no real portal run. Next: merge after the other open branches (records will conflict), rebuild `web`, restart the agent.
- **2026-12-30, Claude Code: AI credit restored; goal essays fixed and deployed (4b0bf7b).** Owner added Anthropic credit. Goal essays failed on every tier because drafts named skills the applicant has not shown. The prompt now lists those skills; `internpilot/agents/writing/verify.py` accepts them only as the direct object of a plain 'I want to learn X' (allowlist, two rounds of adversarial sentences); 'on my own' and similar claims need a cited fact. Real-model check, synthetic profiles, 8 goal questions: 0 accepted before, 5 after. Backend 825 passed, 6 skipped, 1 deselected in four parallel parts; web, extension, ruff, mypy pass. Released from 2ba45af plus this fix only: 081/082, standing answers and hosted cookie controls are still not deployed. Limits: medical-device and FDA wording is still often rejected; no real essay written by the new version yet. The Mac sleeping makes timing tests fail in `scripts/release_gate.sh`. Next: owner reconnects Gmail on the server.
- **2026-12-30, Claude Code: Gmail for every hosted account (aa5007c), deployed 2026-12-30 05:52 UTC.** One service-owned Google web client passed to every agent (`gmail_client()` in `internpilot/gateway/cells.py`, both halves or neither), sign-in-only Email page, missing Gmail permission reported, privacy text corrected, `scripts/set_gmail_client.sh`. On 4b0bf7b plus this: backend 830 passed, 6 skipped, 1 deselected; web 110; extension 19. Finding: Google refuses `/api/mail/gmail/callback` for both existing clients, so no one can connect Gmail on the site today. Live is aa5007c (rollback 4b0bf7b); healthy, data counts unchanged. Main also holds unreleased 080-082, so releases must include f2c4f4a. Next: the owner creates the web client and runs the script; until then the page says Gmail isn't available yet. No real Google sign-in tested.

## Phrase scanner: Python and Rust (2026-12-30, decision 090)

`python scripts/benchmark_text_cpu.py --n 100 --repeat 5 --baseline <checkout of 62bfe8b>`; Apple silicon, Python 3.13,
100 synthetic postings of about 3,500 characters, 620 skill and 354 field phrases, one process per column, medians.

| | before (regex per phrase) | Python scanner | Rust scanner |
|---|---|---|---|
| `skills_in`, per posting | 39.10 ms | 2.96 ms | 0.090 ms |
| `job_disciplines`, per posting | 25.12 ms | 1.47 ms | 0.066 ms |
| full rule-only score, per posting | 51.46 ms | 9.07 ms | 6.37 ms |
| first call (patterns or trie built) | 218 ms | 0.4 ms (patterns compile when first needed) | 3.2 ms |
| call on empty text | 63 us | 20 us | 0.7 us |
| peak process memory | 77.6 MB | 77.5 MB | 77.9 MB |

Inside a Rust-backed `skills_in` call the scan itself is about 27 us; the rest is Python (alias folding and the list
check for ambiguous names such as "C" and "Go"). The two tries hold about 1.4 MB. The wheel is 184 KB and builds in
about 15 s. Scores, skills and fields were identical in all three columns.

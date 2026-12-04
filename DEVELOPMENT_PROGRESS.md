# InternPilot: development progress

This file lets any session resume the architectural migration accurately. Update it at the end of every phase.

## Ground rules (from the spec)
- Incremental migration: preserve form-filling logic, selectors, portal integrations and every fixed bug.
- Each stage: tests → regression → benchmark → security review → commit + push.
- **Real submissions stay off** (`dry_run: true` in the local `config.yaml`) until dry-run testing on the new
  architecture passes **and** the user has set the autonomous operating rules. Live mode was paused on
  2026-12-04 for the migration; it had been enabled on 2026-12-02, and two applications were confirmed then.
- Never commit personal data: `config.yaml`, `.env`, and everything under `data/` stay git-ignored.

## Status

| Phase | State | Commit |
|---|---|---|
| 0. Audit and baselines | done | `phase0` tag |
| 1. Async browser workers, durable queue, idempotent submit | done | `phase1` tag |
| 2. Embeddings, caching, model routing | next | |
| 3. SQLAlchemy, migrations, lifecycle state machine | pending | |
| 4. React dashboard with live events | pending | |
| 5. Ruff, Mypy, structured logging, Compose, CI | pending | |
| 6. Profiling and optimization | pending | |
| 7. Final validation and docs | pending | |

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

## Decisions (ADR log)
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

## Known issues
- The Dockerfile has never been built: Docker isn't installed on the development machine.
- 8 real jobs are needs_input, waiting on the user's answers (SAT/ACT, essays, GPA range…).

- Benchmark CPU-time accounting undercounts Chromium (Phase 6).

## Next steps
Phase 2:
- local sentence-transformer embeddings with a content-hash cache, keeping the hashing embedder as a
  fallback
- matching accuracy check against labeled real postings
- exact and semantic answer caches
- model routing (a cheaper model for classification, extraction and matching review; Opus only for
  personalized writing)
- per-operation, per-application, per-session token accounting
- the new spec thresholds: 85+ priority, 75–84 auto, 60–74 review, <60 skip

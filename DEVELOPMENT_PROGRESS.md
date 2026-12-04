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
| 1. Async browser workers, durable queue, idempotent submit | next | |
| 2. Embeddings, caching, model routing | pending | |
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

## Decisions (ADR log)
- **ADR-001 Async migration over threads.** The synchronous Playwright API is bound to one thread, so
  thread-based concurrency needs one Chromium per worker. The async API shares one browser process across
  isolated contexts, which uses less memory per worker. The form engine is converted mechanically
  (`await` on page calls); the logic is unchanged, and the simulated-portal suite guards against
  regressions.
- **ADR-002 Durable queue before workers.** Concurrency without a durable claim and a submit-intent record
  risks duplicate submissions, so a minimal claim and intent table lands in Phase 1, ahead of Phase 3.

## Known issues
- The Dockerfile has never been built: Docker isn't installed on the development machine.
- 8 real jobs are needs_input, waiting on the user's answers (SAT/ACT, essays, GPA range…).

## Next steps
Phase 1: async browser manager (one browser, a context per job), async form engine, worker pool with
per-domain semaphores, durable claim and submit intent, and a sequential-vs-async benchmark.

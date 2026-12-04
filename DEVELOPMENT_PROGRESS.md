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
| 2. Embeddings, caching, model routing | done | `phase2` tag |
| 3. SQLAlchemy, migrations, lifecycle state machine | next | |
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

- **ADR-005 fastembed over sentence-transformers.** It runs the same sentence-transformer models
  (bge-small-en-v1.5) through ONNX Runtime: +170 MB install instead of ~1 GB+ for PyTorch, with comparable
  CPU inference. The spec allows a demonstrably better alternative; the footprint is the demonstration.
- **ADR-006 Route by measured quality, not by assumption.** Eligibility review moved to Haiku only after it
  matched Opus on real postings (see the Phase 2 table). Written answers stay on Opus.
- **ADR-007 Hashing stays for lexical tasks.** KB lookup, option matching and sentence ranking compare short
  strings, where the hashing embedder is instant and its behavior is already tested on live forms.

## Known issues
- The Dockerfile has never been built: Docker isn't installed on the development machine.
- 8 real jobs are needs_input, waiting on the user's answers (SAT/ACT, essays, GPA range…).

- Benchmark CPU-time accounting undercounts Chromium (Phase 6).

## Next steps (superseded list kept below for history)
Phase 3:
- SQLAlchemy models over the existing schema; Alembic migrations, with the first one adopting the live DB
  without data loss
- explicit lifecycle state machine with persisted transitions; checkpoints
- PostgreSQL compatibility check

Old Phase 2 plan:
- local sentence-transformer embeddings with a content-hash cache, keeping the hashing embedder as a
  fallback
- matching accuracy check against labeled real postings
- exact and semantic answer caches
- model routing (a cheaper model for classification, extraction and matching review; Opus only for
  personalized writing)
- per-operation, per-application, per-session token accounting
- the new spec thresholds: 85+ priority, 75–84 auto, 60–74 review, <60 skip

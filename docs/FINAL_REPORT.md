# InternPilot v2 — final report (Phase 0 → Phase 7)

Date: 2026-12-04. Machine: MacBook Air M4 (10 cores: 4P + 6E, 16 GB), macOS, Python 3.13.
Every number below was measured; the raw JSON is in `docs/benchmarks/`. Where something was not measured, this
report says so.

**Live submission is still disabled** (`dry_run: true`). Everything here is simulated portals, dry runs on real
portals, or eval runs. See "Going live" at the end.

## Summary

| Area | Original (Phase 0) | Final (Phase 7) | Change |
|---|---|---|---|
| Apply stage, 24 applications, default config | 206.5 s (sequential) | 66.3 s (3 workers) | **3.1× faster** |
| Same, 8 workers (dry-run ceiling on this Mac) | — | 32.3 s | **6.4× faster** |
| Same, 1 worker (like for like) | 206.5 s | 196.4 s | 5% faster |
| Throughput | 418 applications/h | 1,303/h (3 workers), 2,676/h (8) | 3.1× / 6.4× |
| Per-application latency, mean / p50 | 8.55 / 6.15 s | 8.13 / 6.54 s (1 worker) | mean −5%, p50 +6% |
| Peak memory, whole tree | 563 MB | 590 MB (1 worker), 865 MB (3), 1,467 MB (8) | about +120 MB per extra worker |
| Matching throughput (deterministic) | 550 postings/s | 1,009 postings/s | 1.8× |
| Eligibility review, cost per posting | $0.02001 (Opus, full prompt) | $0.00039 (Haiku, compressed) | **51× cheaper**, accuracy same or better |
| Written answer, input tokens per call | 2,730 (real usage) | 1,753 (real dry run) | −36% |
| Written answer, cost per call | $0.0257 (real usage) | $0.0197 (real dry run) | −23% |
| Tests | 93 backend | 198 backend (+22 frontend) | 2.1× |
| Line coverage | 82.4% of 2,640 statements | 86.9% of 5,313 statements | +4.5 points on twice the code |
| Lint / type errors | 131 Ruff findings, 135 Mypy errors | 0 / 0 | enforced in CI |
| Resilience scenarios tested | none | 8 failure types, on SQLite and PostgreSQL | |
| 30-minute soak | not tested | 212 applications, 0 errors, no memory, file or thread growth | |

## 1. Speed and throughput

`scripts/benchmark.py --jobs 24 --latency-ms 300`: 24 postings across 4 simulated portal types (Greenhouse-, Lever-,
multi-step- and "modern"-style), 300 ms added to every portal response, FakeLLM, hashing embedder. The Phase 0 code
ran from its tag, with the same harness, **back to back in the same session** as the final code, first and last
(final2-phase0-a and -b), so the machine's state can't explain any difference.

| Run | Wall | Throughput | Mean / p50 / max latency | CPU, all processes | Python CPU | CPU, % of one core | Peak / mean RSS |
|---|---|---|---|---|---|---|---|
| Phase 0, run a | 206.8 s | 417.9/h | 8.56 / 6.16 / 16.90 s | 17.8 s | 6.8 s | 8.6% | 562 / 478 MB |
| Phase 0, run b | 206.3 s | 418.8/h | 8.54 / 6.14 / 16.97 s | 17.7 s | 6.9 s | 8.6% | 564 / 506 MB |
| Final, 1 worker | 196.4 s | 440.0/h | 8.13 / 6.54 / 15.71 s | 19.0 s | 7.2 s | 9.7% | 590 / 544 MB |
| **Final, 3 workers (default)** | **66.3 s** | **1,303.1/h** | 8.18 / 6.52 / 16.11 s | 14.6 s | 3.5 s | 22.0% | 865 / 739 MB |
| Final, 8 workers | 32.3 s | 2,675.6/h | 8.33 / 6.76 / 16.21 s | 12.5 s | 2.4 s | 38.6% | 1,467 / 1,014 MB |

All five runs: 18 verified submissions to the simulated portal and 6 `needs_input` (the attestation question the
portal is designed to ask), so the speedups don't come from skipping anything.

The Phase 0 runs match the original baseline from the start of the project (207.1 s, 417/h, p50 6.19 s), so the
baseline is stable.

Where the speed comes from:
- **Concurrency (Phase 1).** Async Playwright with one isolated browser context per application, a bounded
  durable queue, and per-domain limits. Per-application latency stays flat as workers are added, so the speedup
  is concurrency, not shortcuts.
- **Fixed waits replaced by checks.**
  - After Submit (Phase 6): a fixed 2 s became polling that ends early only when the page shows both a success
    message and a confirmation number.
  - After file uploads (Phase 7): a fixed 1.5 s became an adaptive wait: no request in flight and no DOM change for
    500 ms, capped at the old 1.5 s.
- **Faster matching (Phase 2).** NumPy hashing embedder with cached feature hashes.

### A regression found and fixed along the way
The first Phase 7 run showed the final code at 1 worker was **slower** than Phase 0: 230.7 s vs 207.4 s (p50 8.36
vs 6.16 s). Phase 6 had blamed a similar gap on the machine, and that was wrong. A bisect over the phase tags (1
worker, 8 jobs) found the cause:

| Tag | Wall time |
|---|---|
| phase0 | 69.9 s |
| phase1 to phase5 | 87.8 s each |
| phase6 | 77.2 s |

The cause was a fixed 1.5 s wait after every file upload, added in Phase 1 to protect the Ashby resume-parsing
fix. The adaptive wait that replaced it takes about 550 ms on the simulated portals. It still outlasts the
simulated re-render (it fires 300 ms after the upload) and keeps the relocation fallback from Phase 1.
`test_upload_settle_waits_for_rerender_but_not_longer` and `test_modern_portal_real_world_quirks` guard both
behaviours. After the fix, the 1-worker run is 5% faster than Phase 0.

## 2. CPU, memory and the M4 MacBook Air

- **CPU isn't the limit.** At 8 workers the whole tree uses 39% of one core; Python itself uses 2.4 s of CPU for 24
  applications. The browser does the work, and most time is spent waiting on the portal.
- **Memory is the limit.** Each extra worker costs about 120 MB (one Chromium renderer per context) on top of
  about 600 MB.
- **Memory-aware worker cap** (`effective_workers`): the pool never starts more browsers than fit in memory that is
  free right now, keeping 1.5 GB in reserve.
- **Defaults: 3 workers, 2 per domain.** Real portals deserve politeness, and the daily cap (25) is the actual
  limit on live throughput. 6–8 workers are fine for dry runs on a 16 GB Air.
- **`start --keep-awake`** keeps the Mac from idle-sleeping mid-run (`caffeinate`, tied to the agent's PID).
- **Python process alone, during the 30-minute soak:** 113.6 MB in the first quarter, 109.2 MB in the last; 3.1% of
  one core on average.

## 3. Token consumption and API cost

**Phase 0** (real usage from the local database, aggregates only): 76 calls, $1.82, all on `claude-opus-5-5`:

| Purpose | Calls | Mean input tokens | Cost per call |
|---|---|---|---|
| Matching review | 20 | 3,704 | $0.0185 |
| Written responses | 56 | 2,730 | $0.0257 |

**Final:**

| Measure | Result | Source |
|---|---|---|
| Review prompt | 3,250 → 1,682 tokens (−48%) | Free token-counting endpoint, 40 real postings |
| Answer prompt | 2,887 → 1,793 tokens (−38%) | Same |
| Eligibility review routed to `claude-haiku-5-5` | $0.00039 per review vs $0.02001; 13/16 vs 12/16 against the labels (16/16 against the posting text); 6/6 ineligible caught | Live eval, 16 real postings |
| Written answers on Opus, real dry run | 5 calls, 8,763 input / 3,174 output tokens, $0.0985: **1,753 input tokens and $0.0197 per answer** | `phase7-real-dry-run.json` |
| Cost per application, real dry run | **$0.0164** average over 6 applications. 5 of 6 needed no generated text, and 1 Lever form needed 5 answers ($0.0985) | Same |
| Caches | Exact prompt cache, semantic answer cache (similarity ≥ 0.90, company-specific questions only reused for the same company), embedding cache (110 postings re-embedded in 0.04 s warm vs 35.8 s cold) | Phase 2 |
| Guardrail | `llm.daily_budget_usd: 3.0` | Config |

Caveats:
- The real dry run is 6 applications, so the per-application average depends on how many open-ended questions a
  form asks.
- Postings in the real database had already been scored, so the dry run made no review calls. A new posting adds
  about $0.0004 for its Haiku review when it falls in the review band.
- There is no "Phase 0 cost per application" to compare against: Phase 0 didn't attribute calls to
  applications. The comparison is per call.

## 4. Real-portal dry runs (Phase 7)

`scripts/dry_run_check.py --per-ats 2` ran with the LLM on. It used a backup copy of the real database and forced
dry run, so Submit was never clicked. It took the 2 best-scoring queued postings per ATS.

| ATS | Outcome | Fields filled | Open questions | Time |
|---|---|---|---|---|
| Greenhouse | dry_run_ok | 17 | 0 | 12.8 s |
| Greenhouse | dry_run_ok | 27 | 0 | 17.1 s |
| Lever | needs_input | 20 | 9 (GPA, current company, enrollment, …) | 4.5 s |
| Lever | needs_input | 22 | 6 (offer deadlines, languages, …) | 36.9 s |
| Ashby | needs_input | 14 | 1 (consent to SMS updates) | 9.3 s |
| Ashby | dry_run_ok | 5 | 0 | 6.6 s |

The `needs_input` outcomes are correct behaviour: the profile has no answer for these questions (GPA, for
example), and the agent asks instead of inventing one. Personal consents such as SMS updates are always the
user's call.

## 5. Tests and code quality

| | Phase 0 | Final |
|---|---|---|
| Backend tests | 93 passed (145 s) | SQLite: 196 passed, 2 skipped (533 s); PostgreSQL: 197 passed, 1 skipped (589 s). Skips: the PostgreSQL-only connection-drop test on SQLite, and the semantic-model test (`INTERNPILOT_SKIP_MODEL_TESTS=1`, which CI also sets) |
| Frontend tests (Vitest) | — | 22 |
| Browser end-to-end (dashboard) | — | 1 full journey (Playwright against the production bundle) |
| Line coverage (backend) | 82.4% (2,175 / 2,640) | 86.9% (4,619 / 5,313) |
| Databases tested | SQLite | SQLite and PostgreSQL 17, on every commit |
| Ruff / Mypy | not configured (131 / 135 findings when first run) | 0 / 0; strict typing on 6 core modules |
| Dependency audit | — | `pip-audit` and `npm audit` in CI |
| CI jobs | test | lint, docker (build, non-root, doctor, demo in the container), test, postgres |

## 6. Reliability

**Resilience tests** (`tests/test_resilience.py`, real processes and sockets, pass on both databases):
- **SIGTERM mid-run:** exits 0 in about 1.4 s. Nothing is left `applying`, there are no duplicates, and the browsers
  are gone.
- **SIGKILL mid-run, then restart:** recovery requeues interrupted jobs and flags any cut off after Submit as
  uncertain. Uncertain jobs are blocked from resubmission until the user resolves them. Nothing is ever
  submitted twice.
- **Two agents on the same data:** the second is refused (OS file lock).
- **Portal refusing connections, or accepting and never answering:** the run completes, and retries finish the work
  when the portal returns.
- **Discovery during an outage:** backoff, counted as a source error, no crash.
- **Expired portal session:** `needs_login`, nothing submitted; the retry succeeds after a fresh login.
- **PostgreSQL connections killed repeatedly mid-run:** the pool reconnects, and nothing gets stuck or duplicated.

**Soak tests** (`scripts/soak.py`: the whole system plus 3 simulated dashboard tabs):

| | SQLite, 30 min | PostgreSQL, 15 min |
|---|---|---|
| Applications finished | 212 | 108 |
| Agent error events | 0 | 0 |
| Agent RSS, first → last quarter | 113.6 → 109.2 MB | 88 → 78 MB |
| Open files / threads | 23 → 23 / 16 → 16 | 21 → 16 / 16 → 12 |
| Live events, gaps | 7,473, 0 gaps | 3,861, 0 gaps |
| API p50 / p95 | 9.1 / 20.5 ms | 10.0 / 24.9 ms |
| Client errors | 0 | 0 |
| SIGTERM to exit | 11.1 s (applications in flight), exit 0 | clean, exit 0 |

**Submission safety (unchanged rules, now enforced by the lifecycle):**
- A write-ahead submit intent is recorded before every live Submit click.
- Evidence-based verification: a success message and a confirmation are required before anything counts as
  submitted.
- `submit_uncertain` blocks automatic resubmission, across mirrors of the same posting too.
- A 17-state lifecycle state machine rejects illegal transitions.

## 7. Remaining limitations

- **Simulated benchmarks.** Speed numbers come from simulated portals with 300 ms latency. On real portals, time per
  application is dominated by the portal and its scripts. The real dry runs took 4.5–36.9 s each, and live
  throughput is capped by the daily limit (25) anyway.
- **Small real-world samples.**
  - Real dry run: 6 applications.
  - Routing eval: 16 postings.
  - Matching labels: 110 postings.
  Treat the cost per application and the accuracy figures as indicative, not precise.
- **The adaptive upload wait covers re-renders that start while the page is still busy, or within 500 ms of quiet.**
  A portal that re-renders later than that would wipe filled fields. The Phase 1 fallback (relocating fields by kind
  and label) still applies, and the wait never exceeds the old fixed 1.5 s.
- **Questions only the user can answer** (GPA, offer deadlines, consents, attestations) pause applications. That is
  by design.
- **Docker** is built and smoke-tested only in CI; Docker isn't installed on this Mac.
- **The dashboard has no mobile layout.** Events from an agent in another process arrive within about 1 s.
- **Transition history starts at Phase 3;** earlier state changes were never recorded.
- **PostgreSQL** was tested with a local PostgreSQL 17 cluster and in CI, not against a managed service.

## Going live

Not done, and not to be done without the user. When the user decides:
1. Review the dry-run screenshots in the dashboard.
2. Answer the open questions.
3. Check the operating rules in `config.yaml`:
   - `max_per_day`, `min_seconds_between`, thresholds;
   - `attestations: use_kb` or `pause`;
   - `llm.daily_budget_usd`;
   - preferred and excluded companies.
4. Set `application.dry_run: false`. `auto_submit` is already true.
5. In the dashboard, the live switch also asks for a typed confirmation phrase.

## Reproduce

```bash
python scripts/benchmark.py --label final2-w3 --jobs 24 --latency-ms 300 --workers 3
python scripts/soak.py --minutes 30
python scripts/dry_run_check.py --per-ats 2 --out docs/benchmarks/phase7-real-dry-run.json
INTERNPILOT_LLM=none pytest -q --cov=internpilot
```

For Phase 0, run the same benchmark command from a `git worktree` of the `phase0` tag (the harness has guards for
older code).

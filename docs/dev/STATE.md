# State, tasks and handoff

Checkpoint: `82e81f1` (2026-12-10). `scripts/check_records.py` lists every commit after it.

## Where things stand
| Area | State | Evidence |
|---|---|---|
| Discovery (own engine, no Runway) | done: employer directory over public ATS APIs + MIT community list, per-board schedule and backoff, closes a posting only after two clean misses | `a6c0795`, `tests/test_discovery_engine.py` |
| Matching | done: rules first, local embeddings near the line, ≤40 model reviews a pass | Phase 2, `scripts/eval_matching.py` |
| Applying (dry run) | done on Greenhouse, Lever, Ashby, SmartRecruiters forms; Workday untested past bot check | `tests/test_portals.py` |
| Auto Submit | built; 1 confirmed real submission (Greenhouse, guided window). `dry_run: true` locally | `ccdb4f3`, `6d9d1c3` |
| Obstacles (CAPTCHA, emailed code, refusals) | parked for the person, never bypassed; simulated only | `6010d16` |
| My Profile, résumé versions, saved answers | done; self-ID and work authorization in an encrypted store | `366fe1f` |
| Runtime memory (corrections, provenance, poisoning, stale dates, codes) | done 2026-12-10 | `tests/test_memory_reliability.py` |
| Email (Gmail read-only; Outlook blocked on school admin consent) | done on the real mailbox (Gmail) | `4995fbc` |
| Outreach (recruiter research + drafts; user sends) | done; verified on 7 real companies; nothing sent | `950804d`, `8bf69e8` |
| Cloud (one server, Caddy, backups, sign-in + TOTP) | done for one person | `50275ef`, `deploy/README.md` |
| Multi-user beta (invitation gateway, process per user, admin, tenant caps) | **in progress, uncommitted** (`internpilot/gateway/`, `internpilot/tenant.py`) | Main build session |
| Logos (authentic, employer-sourced incl. NVIDIA) | in progress (uncommitted edits to `internpilot/logos.py`) | Logos session |
| Warm ambient look (dashboard + extension) | done | `15583c2`, `82e81f1` |

## Who is working on what (update when you start or finish)
- Main build (agent, cloud, beta): `internpilot/gateway/`, `internpilot/tenant.py`, `deploy/`, `dashboard/security.py`.
- Logos, discovery and email fixes: `internpilot/logos.py`, `agents/discovery.py`, `sources/`, `db.py` (dedupe).
- Chrome extension restyle: `extension/`. Outreach: `internpilot/outreach/`. Email: `internpilot/mail/`.
- Memory and reliability (this checkpoint): `db.py` KB methods, `agents/resolver.py` memory, records in `docs/dev/`.

## Next step
1. Main build session: commit the (uncommitted) multi-user gateway with its tests (`tests/test_gateway.py`,
   `tests/test_tenant_catalog.py`), then add the cross-agent isolation check from REQUIREMENTS ("Multi-user").
2. With API credit restored: measure prompt caching of the stable prefix (system prompt + candidate facts block,
   ~2,700 tokens per call), using the cost and latency columns of `llm_usage` before and after.
3. Requeue the 4 Ashby jobs failed by the old "no form" misreading; try obstacle handling on a real portal.

## Tests (measured)
- 2026-12-10, before this checkpoint: 153 passed in the memory, profile, mail, LLM and worker files (targeted run).
- 2026-12-10, after (memory checkpoint, local): 458 passed, 2 skipped, excluding `tests/test_logos.py` (fails only
  on the Logos session's uncommitted `logos.py`) and the uncommitted gateway tests; with them included and `-x`,
  300 passed before the logos stop. ruff clean; mypy errors only in the uncommitted `internpilot/gateway/`.
- Standing local exception: `test_assist_mode_clicks_submit_itself` needs a display (passes in CI under xvfb).

## Measurements (2026-12-10, real local database, aggregates only)
Real calls in `llm_usage` (2026-12-02 → 12-09, 248 rows, 35 cache hits), input tokens per call:
matching median 4,752 / p95 5,248; resolve median 5,320 / max 5,593; response median 2,987 / p95 4,927.
Token budgets (`llm.CONTEXT_BUDGETS`) are set from these. `measure_prompts.py --n 30 --budgets`, prompts as sent:

| Task | counted mean / max | local estimate mean / max | budget | over |
|---|---|---|---|---|
| matching (Haiku) | 3,881 / 4,296 | 3,883 / 4,327 | 6,000 | 0 |
| response (Opus) | 4,500 / 4,629 | 4,647 / 4,703 | 6,000 | 0 |
| outreach (Opus) | 4,734 / 4,869 | 4,888 / 4,977 | 6,000 | 0 |

Before vs after this checkpoint: prompt content did not change, so tokens are identical (compression: review
5,280 → 3,886, answer 5,531 → 4,505 mean tokens, n=20, both runs). Matching accuracy (`eval_matching.py`, 110
labeled postings, no LLM) identical before and after: full rubric AUC 0.938 (2 vs 0), NDCG 0.977.
Not measured: LLM answer accuracy, latency and cost of model calls, because the account had no credit
("credit balance is too low"), so every model call falls back. Counting tokens is free and worked.

## Acceptance tests (memory and reliability)
| Scenario | Test |
|---|---|
| Fresh session / resume after compaction | `test_development_records_match_the_repo` (runs `scripts/check_records.py`) |
| Server or worker restart; interrupted application | `test_restart_after_submit_click_never_resubmits`, `test_restart_before_submit_click_requeues_safely`, `tests/test_resilience.py` (SIGKILL a real agent) |
| Résumé update; correcting a saved fact | `test_a_resume_update_retires_answers_written_from_the_old_resume`, `test_correcting_a_saved_answer_clears_answers_written_from_it`, `test_disabling_or_deleting_a_saved_answer_clears_generated_answers`, `test_an_inference_never_overwrites_what_the_person_said` |
| Relevant-experience retrieval; verified-answer reuse | `test_relevant_experience_is_retrieved_for_the_question`, `test_verified_answers_are_reused_and_unverified_are_not` |
| Outdated knowledge | `test_a_saved_date_is_not_todays_date`; employer boards: `test_failing_source_closes_nothing_and_backs_off`, `test_posting_taken_down_closes_after_two_successful_misses` |
| Cross-user retrieval blocked | `test_one_users_memory_is_invisible_to_another` |
| Injected instructions rejected | `test_injected_form_text_never_becomes_verified_memory`, `test_verified_answer_text_cannot_close_its_tag`, `tests/test_mail.py::test_an_email_that_gives_instructions_is_only_labelled` |
| Recovery from a documented error | `test_presubmit_stops_on_a_stale_saved_date` (the stale "Date" answer from the first real runs) |
| Codes not persisted | `test_verification_codes_are_erased_after_they_stop_being_useful` |

## Handoff log (newest first, keep 5)
Format: **date, session: objective.** Changes · Files · Tests · Limits · Next.

- **2026-12-10, main build: invitation-only multi-user beta (uncommitted).** Gateway (`internpilot/gateway/`:
  argon2id accounts, hashed invite links/codes with race-safe redemption, sessions, TOTP, verify/reset tokens,
  waitlist, feedback, admin API + audit, SMTP-or-outbox mailer, one agent process per user with derived keys,
  idle stop and scheduler, proxy incl. websocket), `tenant.py` caps/locks/hold, shared read-only catalog in
  discovery, `catalog`/`gateway` CLI commands, web `src/gateway/*` (auth pages, account, admin, feedback, terms,
  privacy). · Tests: `test_gateway.py` 26 passed, `test_tenant_catalog.py` 10 passed, vitest 39 passed, tsc clean;
  full suite 300 passed then stopped at `test_logos.py` (logos session's uncommitted `logos.py`); two real agents
  through the gateway saw only their own data; full UI walk on localhost (setup, 2FA, invite, join, verify,
  account, admin, feedback). · Limits: not committed or deployed; `discovery.py` also has logos-session hunks
  (commit only own hunks); no Dockerfile/compose/owner migration yet; no dependency or secret scan yet;
  · Next: Dockerfile CMD + compose for
  gateway and catalog, owner data migration (backup first), pip-audit/npm audit/secret scan, docs/BETA.md, commit,
  deploy. Invitations stay off for real users until the owner approves launch.

- **2026-12-10, memory and reliability: records + runtime memory gaps.** Records: `CLAUDE.md`, `docs/dev/*`,
  `scripts/check_records.py`, two subagents. Memory: confirmed answers beat inferences; correcting, disabling or
  deleting a saved answer clears generated answers; form text that reads like instructions never becomes verified
  memory; a stale "Date"/start date blocks Submit and is never reused; verification codes are erased after 60 min;
  per-task context budgets with a once-per-task warning. · Files: `db.py`, `agents/resolver.py`,
  `agents/application.py`, `mail/service.py`, `llm.py`, `profile_changes.py`, `scripts/measure_prompts.py`,
  `tests/test_memory_reliability.py` · Tests: see "Tests". · Limits: the gateway's own isolation is the Main
  build session's (uncommitted); LLM accuracy unmeasured (no credit). · Next: "Next step" above.

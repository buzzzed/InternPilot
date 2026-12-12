# State, tasks and handoff

Checkpoint: `8e2ac06` (2026-12-12). `scripts/check_records.py` lists every commit after it.

## Where things stand
| Area | State | Evidence |
|---|---|---|
| Discovery (own engine, no Runway) | done: verified employer directory (`internpilot/sources/employers.yaml`, 430 employers, 230 readable) over public ATS APIs + official careers APIs (Amazon, Apple, Google, AMD, Oracle HCM, Workable, Jane Street); staged classifier (intern/co-op/student vs new grad/apprentice/full-time); term-aware dedupe; ETag 304s; priority tiers every 20 min; catalog freshness kept separate from tenant copy time; Workday refused on every request incl. redirects | this checkpoint, `tests/test_discovery_engine.py` |
| Matching | done: field-neutral rubric from `internpilot/knowledge/engineering.yaml` (19 fields, 216 skills); eligibility / fit / preferences / confidence kept apart; versioned re-scores never queue | `scripts/benchmark_matching.py`, `scripts/eval_matching.py` |
| Companies page, admin › Discovery | done: monitored / no internships now / unavailable / being added / not monitored / third-party only; catalog health metrics | `internpilot/dashboard/companies.py`, `internpilot/discovery_metrics.py` |
| Applying (dry run) | done on Greenhouse, Lever, Ashby, SmartRecruiters forms; Workday untested past bot check | `tests/test_portals.py` |
| Auto Submit | built; 1 confirmed real submission (Greenhouse, guided window). `dry_run: true` locally | `ccdb4f3`, `6d9d1c3` |
| Obstacles (CAPTCHA, emailed code, refusals) | parked for the person, never bypassed; simulated only | `6010d16` |
| My Profile, résumé versions, saved answers | done; self-ID and work authorization in an encrypted store | `366fe1f` |
| Runtime memory (corrections, provenance, poisoning, stale dates, codes) | done 2026-12-10 | `tests/test_memory_reliability.py` |
| Email (Gmail read-only; Outlook blocked on school admin consent) | done on the real mailbox (Gmail) | `4995fbc` |
| Outreach (recruiter research + drafts; user sends) | done; verified on 7 real companies; nothing sent | `950804d`, `8bf69e8` |
| Cloud (one server, Caddy, backups, sign-in + TOTP) | done for one person | `50275ef`, `deploy/README.md` |
| Multi-user beta (invitation gateway, process per user, admin, tenant caps) | deployed 2026-12-12 (`8e2ac06`: discovery/matching upgrade + homepage; catalog on 0012, accounts migrate on next start, tested on a copy); live audit: SpaceX 13/13, NVIDIA 94%, Microsoft 89%, Lockheed 74% recall vs their own boards; owner data migrated; admin not created yet; no invitations sent | `159a57c`, `0e9a270`, `docs/BETA.md` |
| Public homepage + access pages | done: `/` homepage for signed-out visitors, `/login`, `/join` (and `/invite`), `/waitlist` (and `/request-access`), `/forgot`; `/welcome` for signed-in readers | `web/src/gateway/Home.tsx`, `web/src/test/home.test.tsx` |
| Logos (verified official domain; board, employer site, Wikidata/Commons) | done; sample of 60 eligible companies 9 → 39 with a logo; first full pass is slow (Wikimedia rate limits) | `1b2860d`, `a2349b0`, `tests/test_logos.py` |
| Warm ambient look (dashboard + extension) | done | `15583c2`, `82e81f1` |

## Who is working on what (update when you start or finish)
- Main build (agent, cloud, beta): `internpilot/gateway/`, `internpilot/tenant.py`, `deploy/`, `dashboard/security.py`.
- Discovery and matching (universal engineering upgrade): this checkpoint; no open claim after it.
- Chrome extension restyle: `extension/`. Outreach: `internpilot/outreach/`. Email: `internpilot/mail/`.
- Memory and reliability (this checkpoint): `db.py` KB methods, `agents/resolver.py` memory, records in `docs/dev/`.

## Next step
- Before widening access, test atomic waitlist decisions and managed policy failures. Then address mixed-degree
  exclusions and prioritize approved sources for civil, environmental, petroleum and mining roles. Measure
  fresh unique listings per discipline. Track verified logo coverage separately. See KNOWN_ISSUES.
1. Beta: create the admin account and approve launch before any invitation goes out (owner's call).
   **GitHub Actions is not running:** every CI run since 2026-12-09 fails in seconds with "recent account
   payments have failed or your spending limit needs to be increased". The owner must fix billing; until then the
   gate is the full suite on a clean export of `main` (`git archive HEAD | tar -x -C <dir>`).
2. With API credit restored: measure prompt caching of the stable prefix (system prompt + candidate facts block,
   ~2,700 tokens per call), using the cost and latency columns of `llm_usage` before and after.
3. Requeue the 4 Ashby jobs failed by the old "no form" misreading; try obstacle handling on a real portal.

## Tests (measured)
- 2026-12-12, Codex migration. Gateway, tenant catalog, discovery engine, matching, logos and memory reliability
  had 160 passes plus five blocked loopback binds. All five passed on rerun with network access.
  Record check, Ruff and mypy on the checker passed. Full suite not repeated.
- 2026-12-12, `c1d4c21` + homepage: backend suite all passing except two local flakes that pass on rerun
  (`test_cloud.py` assist tab under load; `test_resilience.py` SIGKILL, KNOWN_ISSUES; one run segfaulted in its
  teardown race and the rest was run separately: 42 passed). ruff, mypy clean; web 42 passed; gateway 37 passed.
- 2026-12-11, universal engineering upgrade: `scripts/benchmark_matching.py` (15 synthetic profiles in
  `profiles/benchmark/`, 190 postings, labels by a separate reviewer who never saw the scorer; no AI calls),
  old → new means. Held-out 71: NDCG@10 0.30 → 0.76, P@10 0.34 → 0.62, R@20 0.55 → 0.87, core postings shown
  0.23 → 0.81, false exclusions 16% → 0%, eligibility accuracy 0.79 → 0.95. Dev 119: NDCG 0.36 → 0.75, false
  exclusions 30% → 0.1%. 51 ms/posting, deterministic. Owner labels (`eval_matching.py`, 110): AUC 0.939 → 0.964,
  NDCG 0.976 → 0.973 (semantic variant 0.981).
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

- **2026-12-12, Codex migration.** Shared instructions in `AGENTS.md`, two project roles under
  .codex/agents, validated by `scripts/check_records.py`. Parallel edits use separate worktrees.
  No runtime or deployment changes. See Tests and Next step above.

- **2026-12-12, homepage: public front door for the beta.** `/` for signed-out visitors (hero with a product preview
  drawn from the app's components and fictional employers, how it works, capabilities, every discipline, what stays
  in the person's hands, closing CTA); sign-in, invitation, request-access and reset pages share its frame;
  `/welcome` for signed-in readers; request access gains a field choice and a bot trap. · `web/src/gateway/Home.tsx`,
  `web/src/gateway/PublicChrome.tsx`. · Checked in a browser at 375, 1024 and 1440 wide. · Limits: no testimonials
  or customer logos (none exist). · Next: owner creates the admin and approves invitations.

- **2026-12-11, discovery + matching: universal engineering upgrade.** Root causes: SpaceX Summer 2027 postings were marked duplicates of the Spring ones (`norm_title` drops terms) and the Spring ones rejected on term; every account got the owner's computer-engineering interests and a global off-target cap; GPA took the max over all schools; unknown clearance counted as no. · Classifier, term-aware dedupe, official readers, directory, scheduler/ETags, field-neutral matcher, Companies page, admin › Discovery, Workday guard, migration 0012. · Tests and benchmark: see "Tests". · Limits: most large industrial/pharma/energy employers are unsupported (KNOWN_ISSUES); during directory building one page fetch was redirected to a Workday host (429, nothing read), now refused in code. · Next: watch admin › Discovery after deploy.

- **2026-12-11, logos and discovery: Microsoft gap, search scope, verified logos.** Root cause: Microsoft's careers
  site is Eightfold (no reader), search required the whole phrase in one field, generic links merged roles. ·
  `1b2860d` Eightfold reader + seeding, posting-specific URL dedupe + repair, `clean_company`, search scope in
  Explore, logos from verified domains only; `1172f16` non-US ISO codes; `a2349b0` brand TLDs, trailing-only legal
  words in logo keys. · Measured on a data copy: Microsoft 68/68 US internships; one pass 350 boards, 775 new;
  logo sample 9 → 39 of 60; details in DEVELOPMENT_PROGRESS.md. · Limits: first logo pass takes hours (Wikimedia);
  AMD and Meta have no postings (Workday / not listed); stored postings need `internpilot recheck` for the location
  fix. · Next: deploy (see "Next step").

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

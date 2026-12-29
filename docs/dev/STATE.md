# State, tasks and handoff

Checkpoint: `03a5fa5` (2026-12-29). `scripts/check_records.py` lists every commit after it.

## Where things stand
| Area | State | Evidence |
|---|---|---|
| Discovery (own engine, no Runway) | done: verified employer directory (`internpilot/sources/employers.yaml`, 430 employers, 230 readable) over public ATS APIs + official careers APIs (Amazon, Apple, Google, AMD, Oracle HCM, Workable, Jane Street); staged classifier (intern/co-op/student vs new grad/apprentice/full-time); term-aware dedupe; ETag 304s; priority tiers every 20 min; catalog freshness kept separate from tenant copy time; Workday refused on every request incl. redirects | this checkpoint, `tests/test_discovery_engine.py` |
| Matching | done: field-neutral rubric from `internpilot/knowledge/engineering.yaml` (19 fields, 216 skills); eligibility / fit / preferences / confidence kept apart; versioned re-scores never queue | `scripts/benchmark_matching.py`, `scripts/eval_matching.py` |
| Companies page, admin › Discovery | done: monitored / no internships now / unavailable / being added / not monitored / third-party only; catalog health metrics | `internpilot/dashboard/companies.py`, `internpilot/discovery_metrics.py` |
| Applying (dry run) | done on Greenhouse, Lever, Ashby, SmartRecruiters (shadow-DOM wizard, simulated; no real SR run yet); Workday untested past bot check. Benchmark: 8 synthetic engineering candidates × 4 portals, entered values audited | `tests/test_portals.py`, `tests/test_application_reliability.py`, `scripts/benchmark_applications.py` |
| Auto Submit | Applications separates fill-only from authorized work and lets users hide or restore completed dry runs. Rescoring respects newer queue actions (c04046b). Built; 1 confirmed real submission (Greenhouse, guided window). `dry_run: true` locally | `ccdb4f3`, `6d9d1c3` |
| Obstacles (CAPTCHA, emailed code, refusals) | Guided browser reconnects to the same form. An authorized application with the dashboard open shows the check in a dashboard dialog; the person completes it and the same application finishes (069). Dry runs and closed dashboards still park in Needs Attention. Profile → Saved answers groups waiting questions. | `fd1e8fd`, `tests/test_dashboard_e2e.py` |
| Stop reasons + recovery of old stops | Lazy dropdown choices, shared same-employer inputs and editable project evidence (b119779). Needs Attention/Applications say why it stopped, what you need to do, what happens next; "Pick up where it stopped" re-checks old failures as dry runs (050). Not yet run on the real database | `104de21` |
| Answers without asking (083) | Closed-world answers from the profile, standard consents, self-correcting confidence (`auto`), old pauses re-read as dry runs, Needs Attention limited to human checks. Replay of 114 distinct real questions, no model: asked 57 → 3. Real model answers unmeasured (no credit) | `internpilot/agents/autonomy.py`, `tests/test_autonomy.py` |
| Per-answer confidence (082) | on main; mode `auto` by default since 083. Held-out synthetic cases: 11 of 11 wrong fills flagged, 5 of 8 right ones flagged too; ordinary forms 0.44 checks per application. Real model accuracy unmeasured | `docs/benchmarks/confidence.md`, `tests/test_confidence_flow.py` |
| My Profile, résumé versions, saved answers | done; self-ID and work authorization in an encrypted store | `366fe1f` |
| Application writing | Essays write themselves (071): intent + limits, 10-dimension evidence ranking, employer brief, one cited model draft or a local draft, style rules, claim verification, quality gate. Forms, recovery and the supervisor clear waiting essays (labelled Written by AI, dry-run re-check). Local benchmark: intervention 0.50 → 0.26, factual 1.00 both. No model benchmark yet (no credit) | `internpilot/agents/writing/`, `scripts/benchmark_writing.py`, decision 071 |
| AI cost platform (072, 077) | on main, deployed 1b13e65 (no API key in production yet). OpenAI and Gemini selectable for managed agents (`INTERNPILOT_LLM_PROFILE`, health card follows the provider, research works without Anthropic web search via Brave results); mocks only, no paid run: provider-neutral inference, tiered router with validated escalation, reserved budgets, plans, admin Costs tab. Measured Dec workload repriced: AI per completed application $0.0141 → $0.0030 (Anthropic profile; escalation rates assumed) | `docs/benchmarks/cost-*.json`, `tests/test_cost_platform.py`, decision 072 |
| Résumé tailoring (078) | per-job keyword coverage (required/preferred/related/missing), tailored copy from verified facts only, PDF + DOCX, versions with SHA-256; Settings: off / approved (default) / auto; an application attaches the approved version only if its bytes match. Explore panel and job drawer | `tests/test_tailoring.py`, `web/src/test/resumeFit.test.tsx` |
| Credits (076) | a completed application (submitted or dry_run_ok) uses one; failures give it back; Economy one-time 5-application trial enforced in the agent (`application.max_total`); usage on Account › Plan | `tests/test_credits.py` |
| Feedback loop, live timeline, daily email (079) | Outcomes (reply/interview rates by résumé version, score, portal; latency; min n=10) on Applications and Analytics; live agent timeline on home; opt-in Daily Flight Report email (Account › Notifications) | `tests/test_outcomes.py`, `tests/test_digest.py`, `web/src/test/liveTimeline.test.tsx` |
| Runtime memory (corrections, provenance, poisoning, stale dates, codes) | done 2026-12-10 | `tests/test_memory_reliability.py` |
| Email (Gmail read-only; Outlook blocked on school admin consent) | done on the real mailbox (Gmail) | `4995fbc` |
| Outreach (recruiter research + drafts; user sends) | done; verified on 7 real companies; nothing sent | `950804d`, `8bf69e8` |
| Cloud (one server, Caddy, backups, sign-in) | Google live, optional owner browser pairing. Legacy recovery preserved | `be61611`, `docs/BETA.md` |
| Multi-user beta (invitation gateway, process per user, admin, tenant caps) | deployed 2026-12-12 (`8e2ac06`: discovery/matching upgrade + homepage; catalog on 0012, accounts migrate on next start, tested on a copy); live audit: SpaceX 13/13, NVIDIA 94%, Microsoft 89%, Lockheed 74% recall vs their own boards; owner data migrated; admin enrollment pending confirmation. MFA enforcement, atomic waitlist decisions and shared spend controls deployed at ce322cb | `159a57c`, `0e9a270`, `docs/BETA.md` |
| Public homepage + access pages | deployed dd26a4e with six-profile demo, paused-access and retry handling. `/` homepage for signed-out visitors, `/login`, `/join` (and `/invite`), `/waitlist` (and `/request-access`), `/forgot`; `/welcome` for signed-in readers | `web/src/gateway/Home.tsx`, `web/src/test/home.test.tsx` |
| Logos (verified official domain; board, employer site, Wikidata/Commons) | done; sample of 60 eligible companies 9 → 39 with a logo; first full pass is slow (Wikimedia rate limits) | `1b2860d`, `a2349b0`, `tests/test_logos.py` |
| Operations and isolation (051–053) | deployed 2026-12-13 in the combined release `999185c` (gate 628 passed): Landlock per agent + confined private Xvfb, subreaper launcher, no-follow gateway file ops, fail-closed compose; Admin › Health (12 areas, email alerts); memory-admitted capacity, crash backoff; restore drill and off-server backup scripts | `docs/LAUNCH_READINESS.md`, `internpilot:3c9cd4ba90d0` on the server |
| Flight log, map, boards, directory and inline fixes (061) | done for dashboard, public pages, brand marks and the Chrome extension (popup, side panel, icons) | `3c9cd4b`, [design](DESIGN.md) |
| Design refinement + link previews + auto-continuation (049) | deployed 2026-12-13 (bd4312e, then the HEAD fix): server-rendered route metadata, preview image, robots/sitemap; status glyphs; OKLCH scales; motion tokens; tablet nav/table fixes; usage-limit resume. Chart Your Course (054) superseded by 055 | `docs/dev/DESIGN.md`, `scripts/autocontinue.py` |

## Who is working on what (update when you start or finish)
- Main build (agent, cloud, beta): `internpilot/gateway/`, `internpilot/tenant.py`, `deploy/`, `dashboard/security.py`.
- Discovery and matching (universal engineering upgrade): this checkpoint; no open claim after it.
- Chrome extension: `extension/` (057, logic unchanged). Outreach: `internpilot/outreach/`. Email: `internpilot/mail/`.
- Application reliability: merged at ecf75ad, live in 999185c.
- Memory and reliability (2026-12-10): `db.py` KB methods, `agents/resolver.py` memory, records in `docs/dev/`.

## Next step
- Deploy and verify hosted cookie controls and separate beta provider credentials before offering sponsored calls. No live agent restart in this update.
- Live 95a763c (2026-12-18, 076–079 and the capacity fix; health 200, no log errors). Accounts migrate to 0014 at their next agent start. The backup fix below reaches the server with the next release.
- Autonomy (083): Auto Submit is on for the owner's live account, so read the marked answers on the first dry-run re-checks before pressing Apply. An AI key with credit is what improves essays and unusual questions.
- Owner-only, blocking a wider beta (`docs/LAUNCH_READINESS.md`): an AI key with credit and a spending limit (Anthropic, or OpenAI/Gemini via `INTERNPILOT_LLM_PROFILE`), SMTP, admin MFA, backup key off the server, GitHub Actions billing; for 50 testers, a 2 vCPU / 4 GB server (`docs/startup/CAPACITY.md`).
- With an owner-approved API budget: `scripts/benchmark_models.py` and `scripts/benchmark_writing.py --model`; until then cost numbers are repricing projections, not measured savings.
- Not started from the 2026-12-17 audit: autopilot authorization rules (#4), cover-letter upload across portals (#5), CREATE-X discovery interviews (owner).
- Owner checks still open: "Pick up where it stopped" on the real database, one SmartRecruiters dry run on a real posting, recovery codes and a fresh sign-in. Never replay uncertain submissions.
- Free capacity step: precompute listing embeddings in the shared catalog (about 0.4 GB less per agent).

## Tests (measured)
- 2026-12-30, autonomy (083). Full backend in five parallel parts: 953 passed, 4 skipped, 1 deselected (display test), 3 failed. `tests/test_workers.py` then passed alone (14); two in `tests/test_stream.py` kept failing on this Mac (swap nearly full) and fail the same way on unmodified 658db32, so CI decides. Web 112, typecheck, build, ruff and mypy clean. No model call, no real application.
- 2026-12-29, confidence (082) merged with 8361296. Full backend in five parallel parts: 902 passed, 4 skipped, 1 deselected (display test). Web 111, extension 19, typecheck, build, ruff and mypy clean.
- 2026-12-23, confidence (082). Full backend in four parallel parts: 853 passed, 4 skipped, 1 deselected (display test). New: `tests/test_confidence.py`, `tests/test_confidence_flow.py` (real browser forms, live Submit held and resumed on the simulated portal). Web 111, extension 19, typecheck, build, ruff and mypy clean. No model call, no real application.
- 2026-12-17, audit slice (076–079). Scoped runs during the work: credits/workers 19, billing/budget 42, research/providers 52, health/gateway 99, submission path 111, outcomes 3, digest 3, ops health 21, tailoring + submission 40; web 107; ruff and mypy clean. Release gate on 1c3d869: records, ruff, mypy, backend 785 passed / 6 skipped / 1 deselected (display test), web 107, extension 19, all PASS. Same commit on local PostgreSQL 17: 786 passed, 2 failed (both read the tenant SQLite file; marked SQLite-only in b44810c, then 20 passed / 2 skipped on PG). Docker image is built and checked on the server at deploy.
- 2026-12-16, startup slice. Full backend on 57e82e9 (cost merge) 759 passed, 4 skipped; on 5fa06d0 (billing) 764 passed, 4 skipped (display test deselected). After f0b07a4: referral/profile 107 and billing/gateway 71 passed. Web 103 passed (one earlier run showed 8 non-reproducing failures, see KNOWN_ISSUES). Matching AUC 0.964.
- 2026-12-16, cost platform (072). Full backend 750 passed, 4 skipped, 1 deselected (display test), 6 failed in `tests/test_cell_isolation.py` (a store-less CellManager; fixed in fedd105, that file and budget/records tests then 42 passed). New: `tests/test_cost_platform.py` 17, writing routed 2, gateway budgets 3. Web 99 passed, typecheck and build; ruff and mypy clean. Matching code unchanged, so `eval_matching.py` is unaffected (labels are local to the main checkout). No paid inference.
- 2026-12-16, essays (071). Full backend 728 passed, 6 skipped, 1 failed: the dashboard self-send portal test ended uncertain (safe) under load, then passed twice alone and in `tests/test_portals.py` (31 passed). New `tests/test_writing_pipeline.py` 28 cases; web 100 passed, typecheck; ruff and mypy clean. `benchmark_writing.py` (16 synthetic candidates × 8 questions, no model): answered 64 → 95 of 128, relevance 0.73 → 1.00, company fit 0.38 → 0.61, numbers 0.75 → 0.85, depth 2.0 → 3.2, factual 1.00 both; still to the person: leadership and AI questions without such evidence. Model run refused: "credit balance is too low".
- 2026-12-16, writing (070). Broad local run during development 696 passed, 4 skipped, 1 display test deselected. Final network-disabled Linux image 185 passed including display test, 42 writing cases, synthetic portal submissions and beta journey. Ruff and mypy passed. No paid inference tested.
- 2026-12-15, dashboard verification (069). Full backend 662 passed, 4 skipped, 1 deselected (display test); final-code rerun of portals, dashboard e2e, cloud, gateway and application reliability below. Web 98 passed, typecheck and build. New: dialog at 1280 and 375 px, self-submit counted once, self-filled token refused, reserved slot never shows the form.
- 2026-12-15, live 79beccf. Health and public Verify, MyProfile and Attention bundles checked. Clean scoped Python 198 passed (including both dashboard journeys), web 98 passed, network-disabled Linux release 114 passed, 1 live lookup skipped. Synthetic Profile save and dropped viewer recovery at 375 and 1280 px. Reused 7e85b682d873 runtime with websockets 17.4 already installed and dependencies checked offline.
- 2026-12-15, live 7e85b68. Split Python runs 400 + 25 + 57 + 174 passed (overlapping browser coverage), 6 skipped. Web 96 passed. Release container 178 passed, 1 skipped. Chromium and WebKit synthetic Google workspace login and restricted admin verified. Encrypted restore drill passed in 14s.
- 2026-12-14, production domain. HTTPS, canonical homepage, health, legacy redirects, www at origin and Google OAuth start verified. Owner sign-in pending.
- 2026-12-14, live c04046b. Split Python regression 642 passed, 6 skipped. Headed assist covered on Linux (113 passed, 1 skipped). Built browser 4 and web 93 passed. Health and deployed draft controls verified.
- 2026-12-14, be61611 and 9be23c0. Clean Python 639 passed, 6 skipped. Linux 109 passed, 1 skipped. Web 93 and built browser suites 4 passed. Google redirect, synthetic browser pairing, photo journey and reduced motion checked.
- 2026-12-14, live 7d55ee9065d7. Linux release 108 passed, 1 opt-in Hunter skipped. Web 93 passed. Synthetic Google first link and repeat sign-in in Chromium and WebKit. GitHub Actions billing still blocked.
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

- **2026-12-30, Claude Code: answers instead of asking (083).** Owner report: Needs Attention asked things the profile settles. New `internpilot/agents/autonomy.py` (closed-world answers, consents, dates, person-only list), confidence mode `auto`, essays always drafted from documented work, old pauses re-read as dry runs, Needs Attention limited to human checks, waiting questions in Profile, failures in Applications. Limits: no model call tested; hard cases no longer held out; assumed answers can be wrong and are marked. Next: read the marked answers on the first re-checks; CI is red only on a pillow advisory with no fixed release.
- **2026-12-29, Codex: publication and access controls (080–081).** Standing answers, owner key separation, burst controls, cookie removal, privacy notice and deployment workflow guards. Targeted Python tests passed (134 plus 3 cookie checks with overlap), 107 web tests, Ruff, mypy and frontend build passed. Verified privacy and sign-out on desktop and mobile in an isolated local gateway. No paid requests or real submissions.
- **2026-12-23, Claude Code: per-answer confidence (082), shadow.** Scoring module, evidence from every answer source, Submit gate, "Check this" cards, off/enforce benchmark with held-out cases. Files: `internpilot/agents/confidence.py`, `sim_portal/hard_cases.py`, `docs/benchmarks/confidence.md`. Security review of the submission path: 2 findings fixed (a scoring error could cost a fill; a dismissed check kept its proposed answer). Limits: synthetic data only, no model call made. Next: shadow on real dry runs, then decide on enforce.
- **2026-12-17, Claude Code: audit at 1b13e65, working features (076–079).** Credits and one-time trial; OpenAI/Gemini for managed agents and provider-neutral research; résumé tailoring with coverage, PDF/DOCX and versions (attachment hash-checked); outcomes feedback loop; live timeline; opt-in daily email; background runs free their slot (measured: 27 s work held 15 min). Files: `internpilot/{tailoring,gateway/digest,dashboard/outcomes}.py`, `docs/startup/CAPACITY.md`. Tests above. Limits: no paid model run or benchmark (no approved budget), OpenAI/Gemini against mocks, capacity is a model from one account's data. Next: deploy, owner items.
- **2026-12-16, Claude Code: startup directive, first slice (073–075).** Referrals tab (exact employer match; referrer fields never the candidate's), Daily Flight Report, cost platform merged (57e82e9), Stripe test-mode billing + Economy/Business/First Class plans (live keys refused), `docs/startup/`. Security review: 6 findings fixed (f0b07a4). Plugins enabled in `.claude/settings.json`. Not done: deploy, model benchmarks (no credit), résumé tailoring. Next: deploy with owner, Stripe test account + prices, tailoring.

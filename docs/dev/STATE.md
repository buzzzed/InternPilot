# State, tasks and handoff

Checkpoint: `e267505` (2026-12-16). `scripts/check_records.py` lists every commit after it.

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
| My Profile, résumé versions, saved answers | done; self-ID and work authorization in an encrypted store | `366fe1f` |
| Application writing | Essays write themselves (071): intent + limits, 10-dimension evidence ranking, employer brief, one cited model draft or a local draft, style rules, claim verification, quality gate. Forms, recovery and the supervisor clear waiting essays (labelled Written by AI, dry-run re-check). Local benchmark: intervention 0.50 → 0.26, factual 1.00 both. No model benchmark yet (no credit) | `internpilot/agents/writing/`, `scripts/benchmark_writing.py`, decision 071 |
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
- Startup roadmap: `docs/startup/PRODUCT_ROADMAP.md` (phases) and `IMPLEMENTATION_STATUS.md` (verified / partial / missing).
- Essays (071, branch claude/essays, not merged or deployed): merge, deploy with the owner's go-ahead, then rerun `scripts/benchmark_writing.py --model` once API credit is back (credit was exhausted 2026-12-16).
- Owner smoke test: returning Google login goes to the workspace, Account and Admin separately require step-up. Follow up on new portal stops without replaying verification or uncertain submissions.
- Review server disk usage before a new base image. Check draft quality against newly confirmed answers. Re-enroll old-domain passkeys after sign-in.
- Check any previously displaced Apply requests in Explore. Never automatically replay them.
0. See `docs/LAUNCH_READINESS.md` (999185c passed restore and isolation). Remaining checks include `scripts/pull_backups.sh` on Mac, Admin Health, AI key, SMTP, MFA and backup key.
1. Before invitations, owner checks recovery codes privately, verifies
   a fresh sign-in and runs their manual production smoke test. Remove obsolete MFA environment flag after confirmation.
   Then address mixed-degree exclusions and coverage in civil, environmental, petroleum and mining roles.
   **GitHub Actions is not running:** every CI run since 2026-12-09 fails in seconds with "recent account
   payments have failed or your spending limit needs to be increased". The owner must fix billing; until then the
   gate is the full suite on a clean export of `main` (`git archive HEAD | tar -x -C <dir>`).
2. With API credit restored: measure prompt caching of the stable prefix (system prompt + candidate facts block,
   ~2,700 tokens per call), using the cost and latency columns of `llm_usage` before and after.
3. The owner opens Needs Attention › "Pick up where it stopped" (or runs
   `internpilot recover` to read the plan first): 4 legacy Ashby + 3 answerable jobs re-check as dry runs. Try one
   SmartRecruiters dry run on a real posting and obstacle handling on a real portal.

## Tests (measured)
- 2026-12-16, essays (071). Full backend 728 passed, 6 skipped, 1 failed: the dashboard self-send portal test ended uncertain (safe) under load, then passed twice alone and in `tests/test_portals.py` (31 passed). New `tests/test_writing_pipeline.py` 28 cases; web 100 passed, typecheck; ruff and mypy clean. `benchmark_writing.py` (16 synthetic candidates × 8 questions, no model): answered 64 → 95 of 128, relevance 0.73 → 1.00, company fit 0.38 → 0.61, numbers 0.75 → 0.85, depth 2.0 → 3.2, factual 1.00 both; still to the person: leadership and AI questions without such evidence. Model run refused: "credit balance is too low".
- 2026-12-16, writing (070). Broad local run during development 696 passed, 4 skipped, 1 display test deselected. Final network-disabled Linux image 185 passed including display test, 42 writing cases, synthetic portal submissions and beta journey. Ruff and mypy passed. No paid inference tested.
- 2026-12-15, dashboard verification (069). Full backend 662 passed, 4 skipped, 1 deselected (display test); final-code rerun of portals, dashboard e2e, cloud, gateway and application reliability below. Web 98 passed, typecheck and build. New: dialog at 1280 and 375 px, self-submit counted once, self-filled token refused, reserved slot never shows the form.
- 2026-12-15, live 79beccf. Health and public Verify, MyProfile and Attention bundles checked. Clean scoped Python 198 passed (including both dashboard journeys), web 98 passed, network-disabled Linux release 114 passed, 1 live lookup skipped. Synthetic Profile save and dropped viewer recovery at 375 and 1280 px. Reused 7e85b682d873 runtime with websockets 17.4 already installed and dependencies checked offline.
- 2026-12-15, live 7e85b68. Split Python runs 400 + 25 + 57 + 174 passed (overlapping browser coverage), 6 skipped. Web 96 passed. Release container 178 passed, 1 skipped. Chromium and WebKit synthetic Google workspace login and restricted admin verified. Encrypted restore drill passed in 14s.
- 2026-12-14, production domain. HTTPS, canonical homepage, health, legacy redirects, www at origin and Google OAuth start verified. Owner sign-in pending.
- 2026-12-14, live c04046b. Split Python regression 642 passed, 6 skipped. Headed assist covered on Linux (113 passed, 1 skipped). Built browser 4 and web 93 passed. Health and deployed draft controls verified.
- 2026-12-14, be61611 and 9be23c0. Clean Python 639 passed, 6 skipped. Linux 109 passed, 1 skipped. Web 93 and built browser suites 4 passed. Google redirect, synthetic browser pairing, photo journey and reduced motion checked.
- 2026-12-14, live 7d55ee9065d7. Linux release 108 passed, 1 opt-in Hunter skipped. Web 93 passed. Synthetic Google first link and repeat sign-in in Chromium and WebKit. GitHub Actions billing still blocked.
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

- **2026-12-16, Claude Code: startup directive, first slice (073, 074).** Referrals tab (confirmed only; No elsewhere; referrer rule before identity), Daily Flight Report (`/api/flight-report`, home page), `docs/startup/` (competitive analysis, CREATE-X, roadmap, status). Matching AUC 0.964 re-measured. Plugins enabled in `.claude/settings.json`. Limits: cost platform still on its branch; Stripe, essays model run and deploy not done. Next: merge cost platform, Stripe test mode, résumé tailoring.
- **2026-12-16, Claude Code: Essays write themselves (071).** `internpilot/agents/writing/` wired into forms, recovery, supervisor and Needs Attention (Written by AI). Private-copy backlog: 6 open essays → 5 written locally, 1 to the person; Needs Attention 11 → 10 items. Security review: 6 findings fixed (posting tools bound to employer clauses, built ≠ led, authorization withdrawn whenever AI answers are recorded, sanitized company/title, stale answers reopen, side-effect-free preview). Limits: no credit, so no model output measured. Next: merge, ask to deploy, model benchmark.
- **2026-12-16, Codex: Application writing (070).** Live 13dfa7a, health and file hashes verified. Shared evidence, exact changes and local draft comparisons. Writing tests use synthetic profiles and stub inference. No real applications.
- **2026-12-15, Claude Code: Verification on the dashboard (069), finishing Codex's handoff.** An authorized application
  shows its check in a dashboard dialog; the person completes it and the same application submits once. Added: solved-token
  detection, uncertain intent on every unproven exit, reserved slot for known-challenge hosts, viewer stays connected when
  minimized. Security review: 3 findings fixed. Live 59dd5ca. Limits: synthetic portals only. Next: one real authorized run.
- **2026-12-15, Codex: Needs Attention and Profile (068).** fd1e8fd + 79beccf. Gateway stream, cell memory, session handoff and answer reuse. See decision 068.
  Verify the next owner-initiated window after refresh. No live employer retry or challenge completion during testing.

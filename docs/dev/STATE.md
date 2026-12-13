# State, tasks and handoff

Checkpoint: `ecf75ad` (2026-12-13). `scripts/check_records.py` lists every commit after it.

## Where things stand
| Area | State | Evidence |
|---|---|---|
| Discovery (own engine, no Runway) | done: verified employer directory (`internpilot/sources/employers.yaml`, 430 employers, 230 readable) over public ATS APIs + official careers APIs (Amazon, Apple, Google, AMD, Oracle HCM, Workable, Jane Street); staged classifier (intern/co-op/student vs new grad/apprentice/full-time); term-aware dedupe; ETag 304s; priority tiers every 20 min; catalog freshness kept separate from tenant copy time; Workday refused on every request incl. redirects | this checkpoint, `tests/test_discovery_engine.py` |
| Matching | done: field-neutral rubric from `internpilot/knowledge/engineering.yaml` (19 fields, 216 skills); eligibility / fit / preferences / confidence kept apart; versioned re-scores never queue | `scripts/benchmark_matching.py`, `scripts/eval_matching.py` |
| Companies page, admin › Discovery | done: monitored / no internships now / unavailable / being added / not monitored / third-party only; catalog health metrics | `internpilot/dashboard/companies.py`, `internpilot/discovery_metrics.py` |
| Applying (dry run) | done on Greenhouse, Lever, Ashby, SmartRecruiters (shadow-DOM wizard, simulated; no real SR run yet); Workday untested past bot check. Benchmark: 8 synthetic engineering candidates × 4 portals, entered values audited | `tests/test_portals.py`, `tests/test_application_reliability.py`, `scripts/benchmark_applications.py` |
| Auto Submit | built; 1 confirmed real submission (Greenhouse, guided window). `dry_run: true` locally | `ccdb4f3`, `6d9d1c3` |
| Obstacles (CAPTCHA, emailed code, refusals) | parked for the person, never bypassed; simulated only | `6010d16` |
| Stop reasons + recovery of old stops | Needs Attention/Applications say why it stopped, what you need to do, what happens next; "Pick up where it stopped" re-checks old failures as dry runs (050). Not yet run on the real database | `104de21` |
| My Profile, résumé versions, saved answers | done; self-ID and work authorization in an encrypted store | `366fe1f` |
| Runtime memory (corrections, provenance, poisoning, stale dates, codes) | done 2026-12-10 | `tests/test_memory_reliability.py` |
| Email (Gmail read-only; Outlook blocked on school admin consent) | done on the real mailbox (Gmail) | `4995fbc` |
| Outreach (recruiter research + drafts; user sends) | done; verified on 7 real companies; nothing sent | `950804d`, `8bf69e8` |
| Cloud (one server, Caddy, backups, sign-in + TOTP) | done for one person | `50275ef`, `deploy/README.md` |
| Multi-user beta (invitation gateway, process per user, admin, tenant caps) | deployed 2026-12-12 (`8e2ac06`: discovery/matching upgrade + homepage; catalog on 0012, accounts migrate on next start, tested on a copy); live audit: SpaceX 13/13, NVIDIA 94%, Microsoft 89%, Lockheed 74% recall vs their own boards; owner data migrated; admin enrollment pending confirmation. MFA enforcement, atomic waitlist decisions and shared spend controls deployed at ce322cb | `159a57c`, `0e9a270`, `docs/BETA.md` |
| Public homepage + access pages | deployed dd26a4e with six-profile demo, paused-access and retry handling. `/` homepage for signed-out visitors, `/login`, `/join` (and `/invite`), `/waitlist` (and `/request-access`), `/forgot`; `/welcome` for signed-in readers | `web/src/gateway/Home.tsx`, `web/src/test/home.test.tsx` |
| Logos (verified official domain; board, employer site, Wikidata/Commons) | done; sample of 60 eligible companies 9 → 39 with a logo; first full pass is slow (Wikimedia rate limits) | `1b2860d`, `a2349b0`, `tests/test_logos.py` |
| Operations and isolation (051–053) | built and validated, **image built, not released**: Landlock per agent + confined private Xvfb, subreaper launcher, no-follow gateway file ops, fail-closed compose; Admin › Health (12 areas, email alerts); memory-admitted capacity, crash backoff; restore drill and off-server backup scripts | `docs/LAUNCH_READINESS.md`, `internpilot:a14d260b103b` on the server |
| Visual identity (flight deck; decision 048) | done for dashboard, public pages, brand marks and the Chrome extension (popup, side panel, icons) | `a70a554`, `52f0008` |
| Design refinement + link previews + auto-continuation (049) | deployed 2026-12-13 (bd4312e, then the HEAD fix): server-rendered route metadata, preview image, robots/sitemap; status glyphs; OKLCH scales; motion tokens; tablet nav/table fixes; usage-limit resume. Homepage dot-matrix reveal considered and left out (see DESIGN.md) | `docs/dev/DESIGN.md`, `scripts/autocontinue.py` |

## Who is working on what (update when you start or finish)
- Codex Chart Your Course from 999185c. course owns public interaction, course-brand owns identity assets.
  Live a14d260b103b, missing newer metadata. Pending animation, QA, integration and release. Preserve Claude logos checkout.
- Main build (agent, cloud, beta): `internpilot/gateway/`, `internpilot/tenant.py`, `deploy/`, `dashboard/security.py`.
- Discovery and matching (universal engineering upgrade): this checkpoint; no open claim after it.
- Chrome extension: `extension/` (flight-deck restyle done on branch claude/extension-flight-deck). Outreach: `internpilot/outreach/`. Email: `internpilot/mail/`.
- Application reliability: merged at ecf75ad, pending release.
- Memory and reliability (2026-12-10): `db.py` KB methods, `agents/resolver.py` memory, records in `docs/dev/`.

## Next step
0. Branches app-reliability and launch-readiness merged into main 2026-12-13 (`docs/LAUNCH_READINESS.md`). After the
   combined release: `deploy/restore-drill.sh` and the in-container isolation check on the server,
   `scripts/pull_backups.sh` on the Mac, confirm Admin › Health. Owner: AI key, SMTP, admin MFA, backup key.
1. Before invitations, owner completes authenticator enrollment, saves recovery codes privately, checks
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
- 2026-12-13, launch readiness. Release gate on a clean export of `4fe7461`: records, ruff, mypy, backend 600 passed
  / 6 skipped / 1 deselected, web 63, extension 19. Resilience+workers+lifecycle 48 passed. Production image
  (Linux, Landlock 11): isolation 20/20, `test_ops_health` 19 passed. Gateway soak (`docs/benchmarks/gateway-soak-*`):
  Linux 2 users cap 1 and Mac 4 users cap 2, 0 cross-account leaks, crash recovery 6.3 s, restart 6.2 s, stop 2.1 s
  with 0 leftovers, peak agent 212 MB, gateway 116 MB.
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

- **2026-12-13, Claude Code: design refinement + auto-continuation.** Owner asked for refinement (not redesign),
  link previews and automatic resume after usage limits. · See 049 and `docs/dev/DESIGN.md`; branch
  claude/design-refinement (its own worktree beside the main checkout), continuation commit already on
  local `main` (not pushed). · Tests above. · Limits: scheduled backstop needs the owner to create it
  (`scripts/autocontinue-backstop.md`; the agent's attempt was refused); the watchdog dies with its session process.
  Merged to local main (not pushed), deployed; production crawler check passed. 60 fps (p95 16.8 ms) on home and
  dashboard. · Next: owner creates the backstop task; first real usage-limit resume to be recorded here.
- **2026-12-13, Claude Code: application reliability.** Measure and fix the application agent across engineering
  disciplines and portals with less needless intervention. · Shadow-DOM and heading-aware scan, review steps,
  submit-like buttons never clicked as Next, degree/enrollment/employment/decline rules, per-block saved answers,
  server stop reasons, safe recovery path (050) with a dashboard card and `internpilot recover`. Security review
  (submit gates) found 7 items; all fixed or noted (Apply all can authorize recovered jobs: a deliberate click). ·
  `agents/{application,profile,resolver,recovery_review}.py`, `ats/forms.py`, `dashboard/{stops,queries,app}.py`,
  `sim_portal/scenarios.py`, `scripts/benchmark_applications.py`, Attention/Applications pages · Tests above. ·
  Limits: no real-portal run; recovery not run on the real database; AI-dependent paths untested (KNOWN_ISSUES). ·
  Next: merge, then the owner runs recovery.
- **2026-12-13, Claude Code: production excellence and launch readiness.** Tenant isolation (Landlock, private
  confined displays, subreaper launcher, no-follow file ops), Admin › Health with alerts, memory-admitted capacity
  and crash backoff, interruptible scoring, catalog index kept for sandboxed agents, backup status/restore drill/
  off-server copy, release gate script, CI path filters; new-student UX fixes (merged from a walkthrough worktree);
  independent security review: 7 findings fixed. · `internpilot/sandbox.py`, `gateway/{cells,display,health}.py`,
  `deploy/`, `scripts/{isolation_check,gateway_soak,restore_check,release_gate,pull_backups}`, `web/src/gateway/Admin.tsx`.
  · Tests above. · Limits: not deployed (permission refused); restore drill not yet run in production; agents touch
  `agents/matching.py`/`supervisor.py` (shutdown flag only). · Next: step 0.

- **2026-12-12, Claude Code: extension in the flight-deck identity.** Popup, side panel and Outreach match the
  dashboard (048): navy, Archivo + Inter bundled (Instrument Serif removed), flat orange only on the primary action,
  amber focus/progress, squared radii, hairlines; icons re-rendered from `docs/brand/app-icon.svg`; palette badge
  colours with explicit text colour. Fixed the "Queued" status label styled as a button (`.accent` clash). ·
  `extension/static/`, `extension/src/logic.ts` · Tests above. · Limits: not loaded in real Chrome (harness only);
  branch not merged or pushed. · Next: owner review, merge.

- **2026-12-12, Claude Code: original visual identity + shared memory.** Owner asked to drop the recognizable
  Claude-generated look and keep one memory for both tools. · Flight-deck identity across tokens, homepage, account
  pages, app controls, favicon and marks (048); `AGENTS.md` names both tools, `.claude/agents/` wrap the Codex roles
  and `check_records.py` verifies them. · Tests above. · Limits: extension not restyled. · Next: unchanged.

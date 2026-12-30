# Known issues and approaches that failed

Keep entries short: symptom, cause, status. Mark fixed ones ~~struck~~ with the commit, and delete them after a
month. A "lesson" goes here only once it was verified (a test, a measured run), not on suspicion.

## Open
- **Malformed answer rate unknown (087).** Unreadable Claude answers used to vanish unbilled and unretried; on branch claude/baml-phase1 they are recorded as `unparsed` and escalate, so recorded AI spend can rise. BAML prints a fixed "Failed to parse JSON object" line to stderr that can't be turned off (no answer text in it).
- **Assumed answers can be wrong (083).** A No for something true but missing from the profile is typed and marked, not asked. Hard synthetic cases: every wrong answer was marked, none high. Keep the profile complete; check marked answers before Apply.
- Seen on the live server 2026-12-30, not fixed: repeated click timeouts on one `<a target=…>` apply link, `document.body` null while reading a page, "too many form steps", and a required field with no label.
- ~~Goal essays rejected on every tier.~~ 4b0bf7b lists unshown skills in the prompt; medical-device and FDA wording still often fails.
- Without model credit, essays are local drafts close to the résumé's wording (verified, labelled Written by AI); the next fill after credit returns rewrites them. A "not on your résumé" question goes to the person with the generic reason.
- Production root volume had 1.3 GB available on 2026-12-16. Preserve rollbacks and encrypted backups. Review old image retention before a dependency rebuild.
- ~~Posting numbers could pass as applicant results.~~ 13dfa7a verifies claims against applicant records, preserves units and rechecks cached prose. Unsupported rewordings may need review.
- ~~Guided window disconnected immediately or disappeared during verification.~~ fd1e8fd fixes conflicting proxy headers and counts Chromium shared pages proportionally where supported. RSS remains the conservative fallback.
- ~~Mesa shader caches prevented backups.~~ 7e85b68 excludes user runtime caches from database scans and archives. Quote multi-host alias values in the server environment for restore drills.
- ~~Identical wording propagated before employer scope checks.~~ 7ecea16 moves propagation into the resolver and captures lazy dropdown choices. Existing dry runs with missing options can use `refresh_missing_choices(db)` for a count and `apply=True` once on request. Only never-authorized, never-challenged dry runs qualify.
- ~~Apply returned to review after a long scoring pass.~~ c04046b guards stale writes and retains eligible authorized queue entries. Old requests stay in review.
- Pre-deploy backup can abort before switching releases if a tenant directory changes during archiving.
  Observed 2026-12-13. Retrying the release with a fresh backup succeeded. Preserve the backup check.
- Admin MFA enforced from ce322cb. Confirm owner enrollment, recovery-code storage and fresh sign-in.
  Autofill mismatch reproduced in a component test, exact historical cause unconfirmed. See docs/BETA.md.
- Landlock and private Xvfb verified on 999185c. Shared host UID and unsandboxed Chromium remain limitations.
- `agents/matching.py` treats mixed titles like BS/MS/PhD as PhD-only and a missing degree as undergraduate.
  Test mixed and unknown credentials alongside explicit graduate-only requirements.
- Anthropic credit ran out twice (2026-12-06, 2026-12-16); restored 2026-12-29. When it is out, calls fall back to templates or the person.
- **Workday** forms untested past the Cloudflare check: they need account creation, which is never automated.
- **Outlook** blocked by the school tenant's admin-consent requirement for `Mail.Read`; Gmail
  is the mailbox in use.
- **`cli assist` passes `submit=False` while `dry_run` is on**, so a guided live run needs
  `apply(job, submit=True, human=True)` from Python. Intended safety, but undocumented in the CLI help.
- **4 real Ashby jobs FAILED** (old "no form" misreading, fixed in `6010d16`) and **45 older paused jobs** with
  stale open questions: a safe recovery path now exists (`internpilot recover`, Needs Attention › "Pick up where it
  stopped"; decision 050) but has **not been run on the real database**: the owner starts it. Read-only plan on a
  copy (2026-12-12): 7 dry-run re-checks (the 4 Ashby + 3 answerable from saved answers), stale questions on
  submitted jobs closed, 12 left to the person.
- **SmartRecruiters**: the real one-click apply page keeps 14 of 15 inputs in open shadow roots (`spl-*`); the
  scanner now reads them (simulated in `sim_portal/scenarios.py`), but no agent run on a real SmartRecruiters page yet.
- **Untested without model credit**: essay quality and relevance, LLM answers to unusual required questions, semantic
  question matching, the LLM fallback for unmatched options. Deterministic paths are measured
  (`scripts/benchmark_applications.py`); model-dependent ones ask the person instead.
- **`test_assist_mode_clicks_submit_itself`** fails in the agent's shell (a headed Chromium cannot start); passes in
  CI under xvfb. `test_resilience` SIGKILL test was seen failing locally on committed code (2026-12-07); passes in CI.
- **CI test job** has outgrown 20 min; the limit is 35 min. Keep new tests fast (no browser unless needed).
- **Docker** is not installed on the development Mac; use isolated Linux containers on the deployment host for image tests.
- The local launchd service may run code older than `main` until someone restarts it (coordinate first).
- **Wikimedia rate limits anonymous clients** (429, Retry-After 15–1000 s; the SPARQL service banned the client for
  ~17 min after a burst). Logo lookups pace Wikimedia at one request per 2 s, wait out short limits and pause on long
  ones; the first full pass over ~1,000 companies takes hours. Companies hit by a limit are retried after 6 h.
- **GitHub Actions jobs are not starting** (2026-12-10: "recent account payments have failed or your spending limit
  needs to be increased"). CI and the deploy that follows it cannot run until the account's billing is fixed.

- **Most large industrial, pharma, energy and civil employers can't be read** (2026-12-11 directory: 156 of 174
  expansion employers): Workday (never queried), Phenom, Avature, iCIMS, Taleo, SuccessFactors, Radancy, or
  robots.txt/403. Caterpillar, Boeing, Siemens, ABB, AECOM, Kimley-Horn, Dow, Medtronic, Toyota, GE Vernova and
  ExxonMobil are listed as unsupported with links; their postings arrive only through third-party lists.
- **Oracle HCM and Jibe counts are first-page only** in the directory notes; Google is read from first result pages
  (`page=` is disallowed by robots.txt), so a few Google internships can be missed.
- **Discovery delay is measurable only for sources that give a time of day**; date-only postings are left out of the
  median (admin › Discovery says so).

- **A new account's first scoring pass is slow on the 1 vCPU server** (2026-12-13 soak: ~1,300 of 7,923 listings
  scored after 3 minutes); its best matches appear late. Fix candidate: embed listings once in the catalog.
- **Agents share `/dev/shm`, the catalog `-shm` index and the network** (residual isolation risks, `docs/BETA.md`).
  A hostile agent could disrupt catalog reads or squat display numbers; nothing private is readable.

- **Dashboard verification is untested on a real portal** (2026-12-15, decision 069). Synthetic fixtures only (checkbox
  token, Ashby-style image challenge). A portal that needs a second Submit after a post-Submit check ends UNCERTAIN by
  design (check the portal); dry-run applications never offer the dialog and still park in Needs Attention.

- **Cost platform assumptions** (2026-12-16, decision 072): tier pass rates and escalation shares are assumed (25% / 20%) until a paid run; the projection labels them. Form-plan agent for unfamiliar forms not built: `resolve` was 0.2% of measured spend and form fields are 96% rules (the `form_plans` table exists, unused). OpenAI and Gemini adapters are tested against mocks only (no keys). Mail classification and rules-only matching do not yet call `count_op`, so the share of work without a model is understated.

## Fixed (keep about a month)
- ~~Application reliability, 2026-12-12 (`scripts/benchmark_applications.py`)~~: SmartRecruiters fields in shadow
  roots unseen ("no application form"); Greenhouse Employment "Company name"/"Title" asked though on the résumé; a
  freshman's employment month guessed; Master's students filled in as Bachelor's; "enrolled during the internship"
  answered Yes for students graduating first; Hispanic/disability declines left blank (unopened dropdowns, unlisted
  wording); one block's saved "Start date month" filled the other block; a button such as "Continue to submit"
  would have been clicked as Next in a dry run (security review).
- **Sandboxed agents could never read the catalog when started while its `-shm` index was absent** (SQLite deletes
  it with the last connection; the Landlock rule is fixed at start). The gateway now holds the catalog open (`cc5ffe8`).
- **Shutdown of a new account waited for its whole first scoring pass (>2 min)**; scoring now stops between batches.
- ~~A saved "Date" answer that was not today's date passed the pre-submit check~~: now blocked, and a today's-date
  field is never answered from memory (2026-12-10, memory and reliability checkpoint).
- ~~Correcting a saved answer left generated answers written from the old one reusable~~: any change, disable or
  delete now clears them (same checkpoint).
- ~~Form question text that reads like instructions could be shown to the model as a verified answer~~ (same).
- ~~Verification codes stayed in the `emails` table indefinitely~~: erased after 60 min (same).
- ~~Ashby "submission unavailable" read as "no form"~~ (`6010d16`). ~~Greenhouse emailed code below a long page
  recorded as uncertain~~ (`171e892`). ~~Single "Physical Address" box got only the street~~ (`788c2f2`).
- ~~"Authorized to work without sponsorship" answered as the sponsorship question~~ (`366fe1f`).

## Approaches that failed (don't retry without new evidence)
- **Retrying a CAPTCHA'd Submit** only provoked more challenges (Ashby 3/3). Now: park, and stop unattended
  Submits on that host for 24 h (ADR-034).
- **Fixed waits for client-rendered forms**: one Ashby form took >10 s. Now adaptive waits capped at the old fixed
  wait (ADR-019/020).
- **Classifying Playwright "target closed" / "context destroyed" as permanent** lost recoverable runs; now retried
  once in a fresh tab.
- **Counting escalations as the quality metric** hid four silent wrong fills (ADR-028): audit entered values.
- **Sharing the dashboard cookie with the extension** (HttpOnly not readable; would open every endpoint) and
  **opening CORS** were rejected for a native-messaging token (ADR-025).
- **LinkedIn search or messaging APIs** offer individuals nothing usable; outreach drafts and the user sends (ADR-032).
- **Treating a source failure as a closed posting** closed live postings; now two clean misses and 6 h (`a6c0795`).
- 2026-12-16 billing (075): security review found 4 billing issues (event lost on failure, out-of-order/foreign subscription events, parallel checkouts, deletion without cancel) and 2 referral issues (substring company match, referrer first/last name filled with the candidate's own); all fixed with tests. Before live billing: refund policy, terms review, owner approval of live keys (refused in code).
- 2026-12-16 web tests: one full `vitest run` reported 8 failures across 5 files that did not reproduce on the next two runs (103 passed). Watch for a timing-dependent test.
- **2026-12-17, local PostgreSQL on macOS:** `pg_ctl start` fails with "postmaster became multithreaded during startup" unless `LC_ALL` is set (e.g. `LC_ALL=en_US.UTF-8`). Use that when running the suite against a throwaway local cluster while CI is blocked.
- **2026-12-17, capacity is modelled, not load-tested:** `docs/startup/CAPACITY.md` uses one account's measured run times. Re-measure after a week of real testers before inviting past 25.
- **2026-12-18, pre-deploy backup stopped a release:** GNU tar exited 1 ("file changed as we read it") while the owner's agent wrote its database journal; `deploy.sh` aborted before changing anything and a retry succeeded. Fixed in `deploy/backup.sh` (exit 1 accepted, journal excluded); the server runs the old script until the next release installs it.
- **2026-12-23, saved answers:** `memory()` in `internpilot/agents/resolver.py` can return a general saved answer before the one saved for that employer when both match the question exactly (row order decides). Fixed only when confidence is on `enforce`, because shadow must change nothing; make it the rule everywhere in its own change. Also, `sim_portal/scenarios.py` still says "ask the person" for essays that InternPilot has written since 071, so `scripts/benchmark_applications.py` counts them as wrong.

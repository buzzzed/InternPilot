# Known issues and approaches that failed

Keep entries short: symptom, cause, status. Mark fixed ones ~~struck~~ with the commit, and delete them after a
month. A "lesson" goes here only once it was verified (a test, a measured run), not on suspicion.

## Open
- Code review 2026-12-12, pending regression tests. In `internpilot/gateway/server.py` approval can issue
  another invitation on retry. Denial does not revoke an existing invite. Make pending decisions atomic.
- `internpilot/tenant.py` interprets malformed policy as personal mode. Require valid policy for managed users.
  In `internpilot/gateway/cells.py` failed usage reads can report zero. Research has a separate allowance
  up to another daily AI budget. Surface unknown spend and test combined limits.
- `agents/matching.py` treats mixed titles like BS/MS/PhD as PhD-only and a missing degree as undergraduate.
  Test mixed and unknown credentials alongside explicit graduate-only requirements.
- **No Anthropic credit** (first seen 2026-12-06, resolved, then reported again by another session). The API returns "credit balance is too low"; every
  model call falls back (templates, or questions to the person). Token counting still works. Tell the user.
- **Workday** forms untested past the Cloudflare check: they need account creation, which is never automated.
- **Outlook** blocked by the school tenant's admin-consent requirement for `Mail.Read`; Gmail
  is the mailbox in use.
- **`cli assist` passes `submit=False` while `dry_run` is on**, so a guided live run needs
  `apply(job, submit=True, human=True)` from Python. Intended safety, but undocumented in the CLI help.
- **4 real Ashby jobs FAILED** by the old "no form" misreading of a temporary refusal (fixed in `6010d16`); they
  need a requeue.
- **45 real jobs paused before the candidate-intelligence change** still carry old open questions; answering one
  answers its equivalents, and Retry re-runs the form.
- **`test_assist_mode_clicks_submit_itself`** fails in the agent's shell (a headed Chromium cannot start); passes in
  CI under xvfb. `test_resilience` SIGKILL test was seen failing locally on committed code (2026-12-07); passes in CI.
- **CI test job** has outgrown 20 min; the limit is 35 min. Keep new tests fast (no browser unless needed).
- **Docker** is not installed on the development Mac; the image is only built and smoke-tested in CI.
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

## Fixed (keep about a month)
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
- **Admin authenticator turned off (owner's request, 2026-12-12).** The server's `.env` has `INTERNPILOT_ADMIN_MFA=off`
  because setup kept rejecting the re-entered password; the admin signs in with the password alone. Turn it back on
  by deleting that line and restarting, then set up the app from the gate screen.

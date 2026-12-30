# Architecture, deployment, security and decisions

The diagram and code map are in `README.md` ("Architecture"). This file holds what a developer needs beyond that.
Alembic head: **0014_tailored_resumes** (a new migration revises it; update this line).

## Shape
- One Python process per person runs the supervisor (discovery, matching, the apply queue, mail polling), the async
  worker pool (one shared Chromium, an isolated context per worker) and the FastAPI dashboard. `start` runs all of
  it; `dashboard` alone is supported, with the agent in another process.
- **Deterministic services:** discovery, dedupe, eligibility rules, scoring, form scanning and filling, lifecycle,
  submit gating, confirmation detection, email rules. **Model calls only where reasoning helps:** borderline match
  review (`matching`, Haiku), field resolution the rules cannot settle (`resolve`, Haiku), written answers
  (`response`, Opus), outreach drafts and recruiter research, email labels when rules give none (`classify`),
  résumé reading (`resume_extract`). Each has a deterministic fallback; the model never chooses an action.
- Interfaces: agents talk through the database (jobs, lifecycle transitions, questions, intents) and typed events;
  the dashboard tails the database over SSE (ADR-011/012). The extension uses a native-messaging token (ADR-025).

## Runtime memory (what is remembered, by whom, and what invalidates it)
| Memory | Where | Rules |
|---|---|---|
| Candidate facts | `data/profile.yaml`, `data/candidate.yaml` (stated facts), encrypted private store (`internpilot/private_store.py`) | Every fact has an id and a source (`agents/candidate.py`); model answers must cite them (ADR-031). Snapshot: `data/candidate_kb.json` |
| Saved answers | `kb_answers` (source, category, scope, verified_at, sensitive, enabled, expires_at) | Only person-confirmed sources (`Database.CONFIRMED_SOURCES`) are used, and an inference never overwrites them. Scope `general` or `company:<name>` (ADR-029). Form text that reads like instructions is never reused |
| Generated answers | `answer_cache` (semantic, scoped by profile+résumé fingerprint), `llm_cache` (exact prompt hash) | Cleared by `Database.clear_generated()` on any profile edit, résumé change, or correction/disable/delete of a saved answer |
| Embeddings | `embeddings` (content-hash key) | Pure function of text; safe to share only within one person's database |
| Résumé | `resumes` (sha256, extracted) | Read once per file hash; the active résumé's hash is part of the fingerprint |
| Workflow | `jobs.status` + `lifecycle`, `state_transitions`, `applications.checkpoint`, `submit_authorizations`, `submit_intents`, `pending_questions`, `question_log`, `events` | Restart: a pending intent becomes uncertain and is never resubmitted; work stopped before Submit is requeued (`Database.recover_interrupted`) |
| Employer and platform | `employers` (board, careers URL, health, backoff), logos under `data/logos`, CAPTCHA hosts remembered 24 h | Re-read from the live board on schedule; the pre-submit check confirms role and employer on the live page before any Submit |
| Email | `emails` (snippet with code masked, label, link) | Codes kept only while shown (60 min), then erased (`MailService.purge_codes`) |
| Operational lessons | for developers: `docs/dev/KNOWN_ISSUES.md`; at runtime: `events`, `question_log`, application `evidence` | Nothing a page, email or posting says ever becomes an instruction or a saved answer by itself |

Context budgets per task: `llm.CONTEXT_BUDGETS` (from measured p95; a prompt over budget is sent and logged
once). Postings reach prompts only as question-relevant excerpts (`rag/compress.py`); unchanged postings are not
re-fetched (content hash) or re-scored; identical prompts are served from `llm_cache`.

## Deployment
- **Local:** launchd LaunchAgent `com.internpilot.agent` (`scripts/install.sh`), single-instance flock, API key
  in the macOS Keychain, dashboard on 127.0.0.1:8765.
- **Cloud (one person):** Ubuntu server, Docker Compose, Caddy HTTPS, Chromium on Xvfb, `data/secrets.enc`
  encrypted with `INTERNPILOT_SECRET_KEY`, nightly gpg backups, health-checked release with rollback
  (`deploy/README.md`).
- **Multi-user beta** (`docs/BETA.md`, deployed 2026-12-11): an invitation-only gateway (accounts, sessions, TOTP, admin) forwards a
  signed-in person's requests only to their own agent process, which opens only its own folder (database,
  profile, résumé, secrets, browser session). One shared catalog process holds public postings only. Tenant
  policy (`internpilot/tenant.py`) locks and caps settings per person. Isolation relies on routing,
  folders and per-account keys. Agents share an OS user and Chromium runs unsandboxed (see docs/BETA.md).
  Separate folders alone cannot contain a compromised process.

## Security rules (enforced in code; keep them)
- Third-party text (postings, form questions, pages, emails) is sanitized (`security.sanitize_untrusted`) and
  wrapped as untrusted data; it never becomes an instruction, a saved answer, or a status change by itself.
- A live Submit needs Auto Submit on, `dry_run` off, an authorization row for that job, passing pre-submit checks,
  and a write-ahead intent (ADR-002/003). Uncertain is never retried automatically.
- Secrets: env var or Keychain locally, `secrets.enc` in the cloud; never in the DB, logs, events or records.
  Verification codes are shown, never typed, and erased after 60 minutes. Passwords are never stored by the agent.
- Dashboard: HttpOnly SameSite=Strict cookie plus a custom header (ADR-013); cloud adds password + TOTP.
- Sensitive questions (salary, legal, criminal, EEO…) never go to a model (ADR-030); self-ID data is encrypted.

## Decisions (one line each; the full reasoning is in DEVELOPMENT_PROGRESS.md under "Decisions")
- 001 Async Playwright over threads · 002 durable queue + submit intents before concurrency · 003 uncertain is a
  state, resolved only by the person (or an exact employer email, 033) · 004 sync facade for the CLI and tests
- 005 fastembed (ONNX) over sentence-transformers · 006 route models by measured quality · 007 hashing embedder for
  short-string lexical tasks
- 008 SQLAlchemy Core, not the ORM · 009 lifecycle derived from status · 010 baseline migration adopts in place
- 011 SSE tails the database, no broker · 012 events invalidate, queries fetch · 013 cookie + custom header
- 014 attestations only in `data/profile.yaml` · 015 subcommands with old flags translated · 016 flock, not PID
  files · 017 lint, don't reformat · 018 graceful first signal · 019/020 waits end early only on full evidence
- 021 Apply reuses the queue · 022 record each answer's source · 023 diagnostics moved, not deleted · 024 nothing
  is applied to unless the person chose it · 025 extension token via native messaging · 026 launchd · 027 Keychain
- 028 measure silent errors, not just escalations · 029 reuse scope follows the question · 030 some questions
  never go to a model · 031 facts carry their source; the model may only cite them · 032 outreach drafts, the user
  sends · 033 email informs, never acts · 034 a human check is parked, never bypassed · 035 the model researches,
  code verifies
- **036 Confirmed beats inferred.** Only person-confirmed saved answers are memory; any change to one clears every
  generated answer (regeneration is cheap; a stale answer is a false statement).
- **037 Codes live only as long as they are useful.** A verification code is needed for minutes; it is erased from
  `emails` after 60 min. A memory-only store was rejected: the dashboard can run in a different process.
- **038 Budgets warn, they don't cut.** Per-task token budgets come from measured p95; exceeding one is logged once
  per task and process, because truncating facts could make an answer wrong.
- **039 Isolation by process and folder, not by user columns** (multi-user beta): a whole class of missing-WHERE
  bugs cannot happen when an agent cannot open another person's database.
- **040 One crawler, read-only copies.** The gateway supervises a single catalog process; each agent reads public
  listing columns from it read-only and never contacts employers, so ten people cost one crawl.
- **041 Logos from verified official domains.** Board logo, then the employer's own site (named by the board, the
  posting or its application host), then Wikidata only when its official website agrees with the employer's links;
  Commons renders the recorded icon/logo. Never a domain guessed from a name. Eightfold career sites are read through
  their robots-allowed `/api/pcsx` search API, paced per host (`1b2860d`).
- **042 Field knowledge is data, matching is field-neutral.** Skills, aliases, related skills, disciplines and degree
  names live in `internpilot/knowledge/engineering.yaml`; the matcher never assumes the candidate's field (no global
  off-target list). Eligibility (mandatory facts; unknown is "uncertain", never a no) is kept apart from fit and from
  the person's preferences (term, country, another field: kept and searchable, held below the review line).
  `MATCH_VERSION` re-scores once per rubric change; a re-score never queues anything for applying.
- **043 Employer identity is separate from how it is read.** `internpilot/sources/employers.yaml` names each
  employer (aliases, domain, industry, fields, tier) and its sources; an employer with no readable source is listed
  as unsupported with the reason, never as zero openings. Every source client refuses Workday hosts on each request,
  redirects included (`internpilot/sources/policy.py`).
- **044 Public homepage in front of the app, same address.** On the beta server a signed-out visitor at `/` gets
  the homepage (`web/src/gateway/Home.tsx`); a signed-in one gets their app there, and can still read the homepage at
  `/welcome`. Its six-profile walkthrough uses fictional data and calls no API.
  Public globe and plane demos use local textures, fixed logos and generated geometry, never private map data.
  The app is a lazy chunk, so the homepage doesn't download the dashboard. Request access stays a waitlist (grants
  nothing); a hidden field drops form-filling bots.
- **Google owner login.** The owner may pair a verified Gmail identity with the pinned password or a revocable browser proof. Normal invitation, MFA and session rules remain in force for other accounts. See docs/BETA.md.
- **045 Beta admission.** Session-bound MFA enrollment rotates the session. Waitlist decisions and redemption share the gateway write transaction boundary.
- **046 Beta AI.** Managed cells require complete policy and gateway admission for paid calls. Serialize through usage commit and stop on unknown accounting (docs/BETA.md).
- **047 Gateway detection.** Only a recognized personal app shell selects local mode. Unexpected responses and outages show a retry screen.
- **048 Flight-deck identity, same token names.** Archivo + Inter, night navy, `#ff6a2b` only for primary actions
  and active state, dawn amber for captions/focus, squared radii. Tailwind tokens keep their names (copper = signal,
  champagne = amber, teal = sky) so a restyle edits `web/src/index.css` and `flight.css`, not every component.
- **049 Server-rendered link metadata; earned success motion; resume after usage limits.** The gateway fills the
  page head per route (`internpilot/gateway/meta.py`); private routes are noindex. Status shows a glyph per state
  and animates a check only on an observed confirmation. Interrupted Claude sessions resume through
  `scripts/autocontinue.py` plus an in-session watchdog (AGENTS.md). Standards: `docs/dev/DESIGN.md`.
- **050 Recovery re-runs are dry runs; stop reasons come from the server.** `internpilot/agents/recovery_review.py`
  plans from the database only (no browser, no model): a job with any submit intent other than `not_submitted`, an
  unconfirmed submission or a duplicate goes to the person, never re-run. A re-check withdraws the job's
  authorization first, so it stops at Submit until the student presses Apply again. `internpilot/dashboard/stops.py`
  turns a status + error into why / what you need to do / what happens next for Needs Attention and Applications.
  Form scans walk open shadow roots (SmartRecruiters' `spl-*` components) and read section headings.
- **051 Tenant isolation by Landlock, not OS users.** Every agent and its browsers start through
  `internpilot/sandbox.py`: write own folder only; read system, code (via `data/.code` links), catalog, models;
  no cross-domain ptrace//proc or signals; compose sets `require` (fail closed). The launcher stays as subreaper
  and kills all descendants. Gateway file ops in account folders never follow links. One private, confined Xvfb +
  cookie per agent. Verified in the image by `scripts/isolation_check.py`. Separate UIDs would need root.
- **052 Health is computed, not logged.** `gateway/health.py` reduces aggregates (no personal data) to
  healthy/degraded/unavailable/unknown cards; unknown is never healthy. Agents record provider state in
  `state.llm_health`, backups in `data/.backup_status.json`. Changes email the admin through the existing mailer.
- **053 Capacity is memory-admitted.** Background starts need `INTERNPILOT_CELL_MB` free (cgroup), visits make
  background runs give way, stopping agents count until they exit, repeated crashes pause background runs.
- **054 Chart Your Course.** Public motion only. One decorative aircraft, one synthetic profile and explicit stage controls. See DESIGN.md.
- **055 Departures / 27.** Split public page and optional motion from account entry. Native workspace scroll, per-account memory shortlist, verified attempt receipts. See DEPARTURES.md.
- **056 Application map.** Signed-in / loads the latest submitted jobs from tenant history. Resolve cities locally, with no external geocoder. /explore retains the dashboard. Public photographs are static examples only.
- **065 Clear drafts.** Store exact eligible dry-run attempt IDs in tenant state after a snapshot check. Only the Applications board filters them. Preserve all evidence, queue state and permissions.
- **068 Guided form recovery.** Check the signed-in session and public Origin at the gateway. Use the cell secret and matching loopback Host and Origin on the private WebSocket. A viewer reconnect never starts a job. The dashboard and extension share a supervisor lock. Profile and Attention use the same question grouping and answer endpoint.
- **067 Google workspace.** A linked, pinned owner gets a restricted session tracked in gateway owner_sessions. Admin and account settings require rotating to an elevated session. HQ estimates are display-only.
- **069 Verification on the dashboard.** Only an authorized, non-dry-run application, with a visible dashboard tab on `?verification=1` and no other guided session, keeps its tab open at a check and shows it in a dashboard dialog (one prompt, never queued or replayed). The person completes the check; the agent never solves it. On-form: continue once the widget is gone, or its token is filled after the person clicked or typed in the viewer; re-run presubmit; click only if URL, button and an unsent form are unchanged. Any other exit from that handoff records an uncertain intent (the person can reach Submit). A host known to answer Submit with a check is clicked only with the prompt slot reserved; the form is shown only if a check follows the click. After Submit: observe-only, unconfirmed ends UNCERTAIN.

- **070 Application writing.** Rank verified claims against the posting and public terminology. The model may propose two evidence orders in one bounded call. Select locally and reject unsupported claims before filling. Refresh the public index with `python -m scripts.refresh_writing_sources` from the repo root. Only reviewed official URLs are fetched.
- **071 Written answers clear themselves.** `internpilot/agents/writing/`: classify the question and read its limits, score verified accomplishments on 10 dimensions (weights per question type, complementary picks), build an employer brief from the posting and official sources (one cached Haiku call), draft once with cited evidence ids (else a deterministic local draft), apply original style rules after HumanWriting's principles (CC BY-SA 4.0, credited, no text copied), verify every claim (numbers, tools, ownership, superlatives) and gate on quality. Forms, recovery and the supervisor write waiting essays; they show as Written by AI (`pending_questions.status = 'written'`), and recording one withdraws the job's submit authorization (a fully written job re-checks as a dry run); a profile change reopens them. Only an explicit employer AI ban, a personal story, undocumented experience or an attestation goes to the person; "in your own words" is not a ban.
- **072 Cost platform.** Every model call goes through `internpilot/llm.py` → `internpilot/inference/` (registry `models.yaml` with verified prices, providers Anthropic / OpenAI / Gemini / OpenAI-compatible / Ollama / vLLM / mock, router, `SpendGuard`). Tier 0 is the deterministic rules; tiers 1–3 are cheap / mid / frontier per `llm.profile`; a task starts at its policy tier (writing now starts on the cheap tier, not Opus) and escalates only when the caller's validator fails (grounding, limits, quality), with complexity and past pass rates raising the start. Limits are reserved at a worst-case estimate before each call and settled after (in-process and over the gateway's R, S and U protocol): per application USD, steps and one frontier escalation, per user day/month, platform day/month, concurrency; an uncertain outcome counts at its estimate. One `llm_usage` row per call, cache hit or failure (provider, tier, cached/reasoning tokens, latency, status, baseline) feeds `internpilot/costs.py`, the admin Costs tab and `scripts/cost_report.py`. Essays keep one core answer per question type and profile version and rebuild only the employer sentence. Plans (`internpilot/gateway/plans.py`, provisional, no payments) set monthly allowances and AI caps.
- **073 Referrals are confirmed facts.** `profile.referrals` (Outreach › Referrals) is the only source of a "Yes" to "Were you referred?"; with none for that employer the answer is "No" (owner rule). Referrer name and email come from the referral; that rule runs before identity fields so "Referrer's full name" is never the candidate's name.
- **074 Daily Flight Report.** `internpilot/dashboard/flight_report.py` builds the day or week from the database only (no model); time saved is an estimate with its stated basis; next actions are listed only for things that exist.
- **075 Billing is Stripe test mode only.** `internpilot/gateway/billing.py`: Checkout and Customer Portal over Stripe's HTTP API; webhooks verified (HMAC, 5-minute tolerance) and applied once per event id (`billing_events`); the plan follows the subscription (active/trialing/past_due keep it, past_due flagged; canceled → Economy). Live keys are refused in code. Plans are Economy (free, 5), Business ($14.99, 100), First Class ($24.99, 250), Beta; old names free/pro/power map to them.
- **076 What uses an application credit.** One completed application per job: submitted, or filled and handed to the person (dry run). Discovery, matching, drafts, failures and the agent's retries never do. Paid plans reset on the 1st (UTC); Economy's 5 are a one-time trial (`application.max_total`, lifetime count). In-flight jobs hold a credit and give it back if they fail; at the limit the pool waits for in-flight jobs rather than stopping (`tests/test_credits.py`). Jobs a person finishes in "Open browser" were admitted under the limit and are not re-checked.
- **077 The server's provider is one setting.** `INTERNPILOT_LLM_PROFILE` / `INTERNPILOT_LLM_FAILOVER` in the gateway .env choose the profile for every managed agent (model-pinned routes are dropped); `OPENAI_API_KEY` and `GEMINI_API_KEY` reach agents like `ANTHROPIC_API_KEY`, nothing else does. Recruiter research is provider-neutral: native web search on Anthropic, otherwise Brave results + structured choice, the same `verify` either way. Adapters still verified against mocks only.
- **078 Tailored résumés are the verified profile, reordered.** `internpilot/tailoring.py`: deterministic ATS skill coverage (knowledge base: required/preferred weights, matched/related/missing), a per-job document that selects and orders existing bullets, projects, coursework and skills (never adds; `grounded` checks every bullet verbatim), PDF and DOCX written without libraries (plain Helvetica text). Versions in `tailored_resumes` (0014); `application.tailor` = approved (default: attach a version the person approved) | auto | off; each application records the file's SHA-256 in `evidence.resume`.
- **079 Daily Flight Report email is opt-in and read-only.** Agents save the last 24 hours as plain numbers in `state.flight_report_daily` every 6 hours; the gateway's monitor reads only that row (read-only, every value type-checked and bounded), and after 13:00 UTC emails people who turned it on (Account > Notifications), once a day, only if the report is under 30 hours old and SMTP is set up (`internpilot/gateway/digest.py`).
- **080 Standing answers.** Employer-wide answers require individual opt-in and defer to saved answers and attestation gates.
- **081 Hosted spending.** Owner provider keys stay out of managed agents. Dedicated beta credentials are optional. Both admission protocols share rolling per-user and gateway limits under the spending lock.
- **082 Every answer carries a confidence level; it can only add caution.** `internpilot/agents/confidence.py` (pure, no model): evidence → high / medium / low, a 0–1 rank and plain reasons. Sources, how closely a saved question matched and how near a different answer was, how the form's option fitted, repair, cached or inferred model answers, essay quality, and contradictions between the profile and saved answers. `application.confidence.mode`: shadow (default: recorded only) | off | enforce. Enforce asks a low answer when required and leaves it blank when optional, and an automatic Submit waits until every medium one is confirmed; an answer with no verdict also stops it. In guided sessions the person reviews and presses Submit. Checks are ordinary `pending_questions` (reason `check`, the proposed answer in `answer`, erased on dismissal); no automatic resolver may close them. Confirming goes through `remember()`; `kb_answers.context` holds a fingerprint of the answer and what contradicted it, so an edit or a profile change ends the confirmation. Verdicts live in `evidence.confidence` without the answer; personal questions get one fixed reason. Results and limits: `docs/benchmarks/confidence.md`. Standing answers (080) count as high unless the profile or another saved answer contradicts them.
- **083 InternPilot answers; the person clears checks.** Owner rule (2026-12-30): what the profile or résumé does not mention is a No, and only something like a CAPTCHA should reach Needs Attention. `internpilot/agents/autonomy.py` runs last, on a question that would otherwise be asked, and says how it settled it: `fact` (computed from the profile), `absent` (No, nothing on file) or `standard` (what every applicant accepts). `absent` and `standard` are confidence source `assumed`, so they are never high and always show on the application. `person_only` is checked first and nothing overrides it: arbitration and other waivers, non-compete, NDA or payment commitments, criminal history and past screening results, ID numbers and birth dates, work authorization the profile leaves unstated, GPA, unlabelled fields, text that reads like instructions. `application.autonomy`: full (default) | ask. Confidence mode `auto` (new default) replaces a low answer with the next source that holds up instead of asking; `enforce` keeps 082's behaviour. An option that states a fact the profile does not ("Yes, I already live there") is low in every mode. Paused applications are re-read once per rules version and profile (`recovery_review.recheck_paused`), only as dry runs with the authorization withdrawn. Needs Attention counts checks, sign-ins, unconfirmed submissions and employer emails; open questions wait in Profile › Saved answers, failures in Applications.
- **084 Cancel an application before Submit.** `state["cancel:<job>"]` = "one" (its own Cancel) or "all" (Cancel remaining). `Database.cancel_application` and `begin_submit` decide under the same job lock, so exactly one wins, across processes too; after the click the answer is `too_late` and nothing changes. A queued or retrying job goes back to its status before Apply at once; one being filled stops at the next field, step or gate (`_check_halt`) with attempt status `cancelled`, and `claim_job`, the pool and restart recovery never start it. Only the person clears it (Apply, guided window, CLI). Apply all leaves out "one", not "all". If the person may have sent the shared form themselves, it stays uncertain. Notices float: a notice in the page flow moved the rows under the pointer, so Cancel hit the wrong job.
- **085 One Google client reads Gmail for every hosted account.** It identifies the service, so it is shared with agents, unlike owner provider keys (081); each sign-in token stays in that account's own `secrets.enc`. It is separate from the Continue with Google client. Residual risk: a compromised agent could read the client secret, which opens no mailbox without a person's own code or token.
- **086 Where someone lives is a fact; moving is a yes.** "Located in X and open to hybrid" is answered from the profile's location (`lives_question` in `internpilot/agents/profile.py`), never from willingness, and never assumed without one. "Located in or willing to relocate" stays a yes.
- **087 An unread question is never a No, and an answer counts only if the page shows it.** Ages other than 18, labels that point to text the scan did not find (`unseen_question`) and bare headings go to the person instead of the closed-world No or the model. Dropdown choices are read back and retried once. Email confirmation, emailed codes and "I agree" dialogs over a form are the person's steps; only a plain notice with one close button is closed.
- **088 BAML is a second reader for form questions, on by default (owner's decision).** `llm.baml: repair` applies to `QuestionResolver.reason` only: a finished answer Pydantic can't parse is read by BAML (`internpilot/inference/baml_contracts.py`, `baml-py` v0; without the package, or if it crashes, Pydantic reads alone) before a dearer tier is paid, and only if every word is accounted for. BAML never sends a request; Pydantic, evidence checks, budgets, cache and routing still decide. The Anthropic adapter now parses answers itself, because the SDK helper raised before usage was read: unreadable answers are recorded (status `unparsed`; `invalid` means a check failed) and escalate. Not expanded: the benefit depends on a malformed rate nobody has measured ([benchmark](../benchmarks/baml.md)).
- **090 Phrases are found in one pass; Rust is optional.** `PhraseScanner` (`internpilot/knowledge/phrases.py`) answers "which vocabulary phrases does this text name" for `skills_in` and `job_disciplines`. `phrase_rx` is the definition; the Rust trie (`rust/internpilot_native`, PyO3, no unsafe code) and the Python fallback must equal it. Without the extension, with `INTERNPILOT_NATIVE=0`, for non-ASCII phrases or text with lone surrogates, Python runs. Build into the active venv (needs Rust 1.85+): `pip install ./rust/internpilot_native`, or `maturin develop --release -m rust/internpilot_native/Cargo.toml`. Not in requirements.txt or the Docker image: most of the gain is in the fallback.

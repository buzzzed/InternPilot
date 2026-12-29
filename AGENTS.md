# InternPilot: development instructions (Codex and Claude Code)

This file is the one shared source for both tools: Codex reads it directly, Claude Code reads it through
`CLAUDE.md` (which only imports it). Project memory lives in `docs/dev/` and git, never in a tool's private
memory, so either tool can pick up where the other stopped. Edit this file, not `CLAUDE.md`.

InternPilot finds internships, scores them against the candidate's verified profile, and fills and (only when
authorized) submits applications on employers' own portals. Python 3.12+/FastAPI, SQLAlchemy Core + Alembic,
async Playwright, React dashboard (`web/`), MV3 Chrome extension (`extension/`). Invitation-only beta.

## Engineering ownership
Own engineering, architecture, creative direction and product design. Treat feedback as desired outcomes,
challenge assumptions and fix root causes. Own usability, accessibility and reliability through validation.
Break complex work into outcomes, dependencies and acceptance checks. Research where useful, implement,
inspect actual results (including rendered UI across screen sizes), refine and integrate. Coordinate specialists
when useful and verify their work. Report measured results, limits and priorities in the existing handoff.
Preserve working systems and keep context focused. Use the authorization boundaries below.

## Start of every session (and after a context reset or compaction)
1. `.venv/bin/python scripts/check_records.py`: verifies these records against the repo and lists commits and uncommitted
   paths since the last checkpoint. Read any commits it lists before trusting `docs/dev/STATE.md`.
2. Read `docs/dev/STATE.md` (where things stand, next step, handoffs), then whichever of
   `docs/dev/ARCHITECTURE.md`, `docs/dev/REQUIREMENTS.md` and `docs/dev/KNOWN_ISSUES.md` your task touches.
3. `git status`: inspect staged, unstaged and untracked work plus git worktree list.

The code, tests and git history are the source of truth. If a record disagrees with them, fix the record.
`DEVELOPMENT_PROGRESS.md` is the append-only history of measurements; don't read it whole. Search it.

## Never
- Commit `data/`, `config.yaml`, `.env`, résumés, credentials, cookies, receipts or application records.
- Turn off `dry_run`, turn on Auto Submit, submit a real application or send a recruiter message without the user's
  explicit go-ahead in chat. Tests keep real submissions and messages off.
- Invent candidate facts. By the owner's rule (2026-12-30, decision 083) a yes/no question about something the profile
  does not mention is a No, and standard consents are accepted. Keep both only in `internpilot/agents/autonomy.py`, marked on
  the application. What its `person_only` lists goes to the person, never to a guess.
- Bypass a CAPTCHA or bot check, or type an emailed or one-time code. Park the application for the person.
- Enable Runway (its terms forbid automated access), automate LinkedIn, or query Workday career sites.
- Put secrets, tokens or personal details (names, emails, phone numbers, company-specific applications) in
  records, commits, logs or tests. Use synthetic data (`profiles/example_profile.yaml`, `sim_portal/`).
- Stash, reset, switch branches or rewrite history: other sessions' uncommitted work lives in this checkout.

## Parallel work
- Start independent edits in separate worktrees (Codex Worktree chats or Claude Code worktree sessions) from the same reviewed commit. Give each a
  distinct branch, scope and tests. Keep private config, live databases and launchd out of worktrees.
  Use isolated dependencies, synthetic fixtures and separate ports. Serialize schema changes and handoffs.
- Check staged and unstaged diffs before editing. Preserve other work and stage only your hunks.
  Commit as buzzzed <72813409+buzzzed@users.noreply.github.com>. Validate before pushing or deploying.
  Own routine engineering decisions. Ask before destructive or irreversible actions, new financial commitments,
  risks to production data, real applications or recruiter messages. A main push can trigger deployment.
- One integrator reviews diffs, merges one branch at a time and reruns combined checks. Coordinate any
  restart of com.internpilot.agent first and run only committed backend code.
- Preserve deterministic rules, SQLAlchemy Core, DB-backed lifecycle/SSE, runtime provider and mail integration.
  New Alembic revisions must extend the current head. Update ARCHITECTURE.md and coordinate with other sessions.
- Keep each person's memory, cache, browser, keys and prompts separate. Share only public listings.
  Follow ARCHITECTURE.md for untrusted input, confirmed facts, sensitive fields and all Submit gates.
  Never automatically retry an uncertain submission.

## Checkpoint and handoff (when you finish a task or a context is getting long)
1. Update `docs/dev/STATE.md`: the status rows you changed, "Next step", test results (measured, with date), and
   a handoff entry at the top of the log (format in that file). Keep the 5 newest entries; move older ones into
   `DEVELOPMENT_PROGRESS.md`.
2. New bug or failed approach: `docs/dev/KNOWN_ISSUES.md`. New decision: one line in `docs/dev/ARCHITECTURE.md`.
3. Set `Checkpoint:` in STATE.md to the commit your records describe (the commit before the records commit is
   fine), run `.venv/bin/python scripts/check_records.py`, then commit the records with your change.
Records have line caps (see `scripts/check_records.py`). Summarize instead of appending.

## Resuming in Codex
Reopen the same thread or use `codex resume <session-id>`. Check the current worktree, records and any active
Claude tasks before continuing. Record outstanding acceptance checks in STATE.md. For requested auto-resume,
use a temporary thread heartbeat only for interrupted tasks. Respect limits, avoid parallel writers, remove on completion.

## Resuming after a usage limit (Claude Code desktop)
A session cut off by "You've hit your 5-hour limit" (or the weekly one) resumes by itself after the reset:
1. At the start of long work: `.venv/bin/python scripts/autocontinue.py register --task <slug> --session <local_ id>
   --objective "..."` (the id is `get_session self`), then arm an in-session watchdog with CronCreate, recurring at
   `7,27,47 * * * *`, prompt: "[autocontinue watchdog for task <slug>] If your previous turn ended on a usage-limit
   message, continue from your last step; if the task is done or canceled, run autocontinue.py finish, CronDelete
   this job and stop; otherwise reply 'watchdog: ok' only." Firings while limited are rejected at no cost.
2. Backstop for restarted or unloaded processes (their session-only cron is gone): a desktop scheduled task every 3
   hours that runs `autocontinue.py due --json --mark` (local files only) and messages each due session. The owner
   creates it from `scripts/autocontinue-backstop.md` (the agent's attempt was refused by the permission check).
3. At checkpoints: `autocontinue.py checkpoint --task <slug> --remaining "..." --validation "..."`; keep the
   durable story in the STATE.md handoff. When done or canceled: `autocontinue.py finish --task <slug>
   [--canceled]` and CronDelete the watchdog. `autocontinue.py status` shows every task. Never buy usage credits.

## Commands
```bash
.venv/bin/python -m pytest -q -p no:cacheprovider       # full backend suite (~20 min; run in the background)
.venv/bin/python -m pytest -q tests/test_memory_reliability.py   # memory and reliability acceptance tests
.venv/bin/ruff check . && .venv/bin/mypy                                     # lint and types (CI runs both)
(cd web && npm run typecheck && npm test)                # dashboard
(cd extension && npm test)                               # extension
.venv/bin/python scripts/measure_prompts.py --n 40 --budgets       # tokens per task vs budget (free counting endpoint)
.venv/bin/python scripts/eval_matching.py                          # matching accuracy on local labels (no LLM)
gh run list --limit 3                                    # CI: green on SQLite and PostgreSQL = done
```
`test_assist_mode_clicks_submit_itself` needs a display: it fails in the agent's shell and passes in CI under xvfb.

## Subagents
Roles are defined once in `.codex/agents/*.toml` (Codex); `.claude/agents/*.md` are thin Claude Code wrappers that
load the same instructions. Change a role in the `.toml` only. Delegate independent checks when useful. Use qa-runner for scoped verification and security-reviewer
for submission, email, outreach, memory, prompt, API, deployment and tenant changes. Pass the base
commit and touched paths. Keep implementation ownership with the parent and request concise evidence.

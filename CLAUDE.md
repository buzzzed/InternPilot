# InternPilot: instructions for Claude sessions

InternPilot finds internships, scores them against the candidate's verified profile, and fills and (only when
authorized) submits applications on employers' own portals. Python 3.12+/FastAPI, SQLAlchemy Core + Alembic,
async Playwright, React dashboard (`web/`), MV3 Chrome extension (`extension/`). Invitation-only beta.

## Start of every session (and after a context reset or compaction)
1. `python scripts/check_records.py`: verifies these records against the repo and lists commits and uncommitted
   paths since the last checkpoint. Read any commits it lists before trusting `docs/dev/STATE.md`.
2. Read `docs/dev/STATE.md` (where things stand, next step, handoffs), then whichever of
   `docs/dev/ARCHITECTURE.md`, `docs/dev/REQUIREMENTS.md` and `docs/dev/KNOWN_ISSUES.md` your task touches.
3. `git status`: other sessions edit this same checkout at the same time (no worktrees).

The code, tests and git history are the source of truth. If a record disagrees with them, fix the record.
`DEVELOPMENT_PROGRESS.md` is the append-only history of measurements; don't read it whole. Search it.

## Never
- Commit `data/`, `config.yaml`, `.env`, résumés, credentials, cookies, receipts or application records.
- Turn off `dry_run`, turn on Auto Submit, submit a real application or send a recruiter message without the user's
  explicit go-ahead in chat. Tests keep real submissions and messages off.
- Invent candidate facts or answers. A missing fact goes to the person, never to a guess.
- Bypass a CAPTCHA or bot check, or type an emailed or one-time code. Park the application for the person.
- Enable Runway (its terms forbid automated access), automate LinkedIn, or query Workday career sites.
- Put secrets, tokens or personal details (names, emails, phone numbers, company-specific applications) in
  records, commits, logs or tests. Use synthetic data (`profiles/example_profile.yaml`, `sim_portal/`).
- Stash, reset, switch branches or rewrite history: other sessions' uncommitted work lives in this checkout.

## Working alongside other sessions
- **Ownership.** Before editing a file, check `git diff <file>`. Hunks you didn't write belong to another session:
  leave them alone, and commit only your own (`git diff <file> > p.diff`, delete the other hunks from `p.diff`,
  then `git apply --cached p.diff`). Areas and their usual owners are listed in `docs/dev/STATE.md` ("Who is
  working on what"). Claim an area there before a large change.
- **Commits.** `git -c user.name=buzzzed -c user.email=72813409+buzzzed@users.noreply.github.com commit`, ending
  the message with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Push to `main` only when the task says to.
- **Migrations.** A schema change needs a new file in `internpilot/migrations/versions/` revising the current head
  (named in `docs/dev/ARCHITECTURE.md`; `check_records.py` fails until you update it there). Announce it in the shared notes.
- **Service.** The local agent runs under launchd (`com.internpilot.agent`). Message the other sessions before
  restarting it, and restart only on committed backend code.
- **Shared notes.** Cross-session findings and handover notes go in the group's side-session notes folder, not in
  chat messages. Facts that outlive the group go into these records.

## Checkpoint and handoff (when you finish a task or a context is getting long)
1. Update `docs/dev/STATE.md`: the status rows you changed, "Next step", test results (measured, with date), and
   a handoff entry at the top of the log (format in that file). Keep the 5 newest entries; move older ones into
   `DEVELOPMENT_PROGRESS.md`.
2. New bug or failed approach: `docs/dev/KNOWN_ISSUES.md`. New decision: one line in `docs/dev/ARCHITECTURE.md`.
3. Set `Checkpoint:` in STATE.md to the commit your records describe (the commit before the records commit is
   fine), run `python scripts/check_records.py`, then commit the records with your change.
Records have line caps (see `scripts/check_records.py`). Summarize instead of appending.

## Commands
```bash
.venv/bin/python -m pytest -q -p no:cacheprovider       # full backend suite (~20 min; run in the background)
.venv/bin/python -m pytest -q tests/test_memory_reliability.py   # memory and reliability acceptance tests
ruff check . && mypy                                     # lint and types (CI runs both)
(cd web && npm run typecheck && npm test)                # dashboard
(cd extension && npm test)                               # extension
python scripts/measure_prompts.py --n 40 --budgets       # tokens per task vs budget (free counting endpoint)
python scripts/eval_matching.py                          # matching accuracy on local labels (no LLM)
gh run list --limit 3                                    # CI: green on SQLite and PostgreSQL = done
```
`test_assist_mode_clicks_submit_itself` needs a display: it fails in the agent's shell and passes in CI under xvfb.

## Subagents
`.claude/agents/qa-runner.md` (runs the suite, separates known flakes from regressions) and
`.claude/agents/security-reviewer.md` (reviews a diff against the security rules). Use them for changes to
submission, email, memory, multi-user or prompt code. Other roles (frontend, discovery, outreach…) are sessions
with an owned area, not subagents.

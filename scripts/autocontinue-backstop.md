# Backstop scheduled task (desktop app → Scheduled → New task, folder ~/Documents/InternPilot)

Title: InternPilot: resume work after usage limits · Schedule: every 3 hours (cron `41 1-23/3 * * *`).
It covers sessions whose process the app unloaded or restarted, which lose their in-session CronCreate watchdog.
Pause it when `python3 scripts/autocontinue.py status` shows no active task. Prompt:

```
You are the backstop that resumes InternPilot development sessions stopped by a Claude usage limit. Spend as few
tokens as possible.
1. Run exactly: cd /Users/gavinmullen/Documents/InternPilot && python3 scripts/autocontinue.py due --json --mark
   It reads only local files and prints {"due": [{"task", "session", "why", "message"}], "active_tasks": N}.
2. If "due" is empty, say "Nothing to resume (N active tasks)." and stop with no other tool calls.
3. For each due entry, send entry.message verbatim to entry.session (a local_... id) with SendMessage (`to` = the
   id) or mcp__ccd_session_mgmt__send_message: one message per session. Do not read transcripts, start sessions or
   do the work yourself.
4. Reply with one line per session (task, session, delivery result) and stop. Never buy usage credits or change
   settings. If the command fails, report its error in one line and stop.
```

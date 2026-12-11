# Invitation-only beta (about 10 people)

The cloud server runs one InternPilot per person behind a small accounts service (the gateway). Nobody can create
an account without an invitation, and public sign-up does not exist: there is no setting that turns it on.

## How it fits together

```
browser ── Caddy (HTTPS) ── gateway :8765 ──┬── /gw/*  accounts, invitations, admin  (data/gateway.db)
                                            ├── /api/*, /receipts/*, live view ──► that person's own agent
                                            │       127.0.0.1:<random port>, data/users/<id>/
                                            └── catalog crawler ──► data/catalog/internpilot.db (public listings)
```

* **Gateway** (`internpilot/gateway/`): accounts, sign-in, invitations, the admin dashboard, rate limits,
  security headers, and a proxy that forwards a signed-in person's requests to their own agent and nobody
  else's. It is the only thing reachable from the internet (through Caddy).
* **One agent per person** ("cell"): the ordinary single-user app, started on demand from `data/users/<id>/`
  with its own config, database, profile, resume, receipts, browser session and `secrets.enc`. Its secret
  key is derived from the master key for that account, so one agent can't decrypt another's secrets. It listens
  on 127.0.0.1 only and accepts requests solely from the gateway (a random secret per start). At most
  `max_running_agents` run at once (default 2 on the 1.6 GB server); idle ones stop after `idle_minutes`, and a
  scheduler wakes accounts with queued work in turn.
* **Beta limits** (`internpilot/tenant.py`): a beta user's agent is always in dry run until the administrator
  turns on live submissions, its daily applications, workers, AI spend and outreach are capped, and it can't
  change the AI provider, discovery or the dry-run switch. The administrator's own agent runs without limits.
* **Shared catalog**: one crawler reads employer boards for everyone and keeps public listing columns only. Each
  agent copies new listings from it through a read-only connection and never crawls employers itself.

## Accounts

* Passwords: Argon2id, 12+ characters, common and email-based passwords refused.
* Sessions: random 256-bit tokens stored as SHA-256 hashes, `__Host-` cookie (Secure, HttpOnly, SameSite=Lax),
  30-day maximum and 14-day idle limit, revocable per device or all at once (password change signs out the rest).
* Two-factor: authenticator app with 8 one-time recovery codes. Required for the administrator.
* Email verification, password reset (single-use, 30 minutes), account export and deletion.
* CSRF: writes must come from the site's own origin with a JSON body; cross-site requests are refused.
* Rate limits on sign-in, registration, invitation checks, password reset, waitlist and feedback.
* Wrong-password and reset answers are the same whether or not an account exists.

## Administrator

**First start.** At the first start after this version is deployed, the gateway moves the single-user data
into an account folder (`internpilot/gateway/migrate.py`; `deploy.sh` takes an encrypted backup first) and
prints a one-time setup link in the log:

```bash
ssh root@SERVER 'cd /srv/internpilot && docker compose logs app | grep "Create one at"'
```

Open it, choose your email and password, and add an authenticator app. That account owns the migrated data.

**Inviting someone.** Admin → Invitations → New invitation. You get a link and a code (`XXXX-XXXX-XXXX`);
lock it to one email address if you know it. Invitations are single-use by default and expire after
`invite_days` (7). Send the link yourself, or have the server email it once SMTP is set up. Revoke any time.
Requests from the waitlist can be approved (an invitation is created) or declined from Admin → Waitlist.

**Accounts.** Suspend or restore, revoke sessions, stop someone's agent, send a reset link, change their
limits, or delete the account. Admin → Controls has the kill switches (registration, waitlist, all agents),
the platform AI budget and the default limits. Live submissions for beta users stay off unless you turn them on
there (two clicks).

**What the administrator sees.** Account facts (email, dates, status), usage and cost totals, storage, feedback,
security events and the audit log. Not anyone's profile, resume, answers or applications.

## Email

Without SMTP settings, messages are held in Admin → Email: verification links are not emailed, and people
can still use their account. To send email, put these in `/srv/internpilot/.env` and redeploy:

```
INTERNPILOT_SMTP_HOST=...  INTERNPILOT_SMTP_PORT=587  INTERNPILOT_SMTP_USER=...  INTERNPILOT_SMTP_PASSWORD=...
INTERNPILOT_MAIL_FROM=InternPilot <beta@your-domain>
```

## Cost

The server is one 2 GB VM (about $10–12/month whatever the number of people). AI spend is per account
(`llm_usage` in each database): capped at `daily_ai_usd` (default $1) per person per day and
`monthly_ai_usd_platform` ($40) in total; over the platform budget every beta agent pauses. Admin → Overview
shows each person's AI spend this month and the server's share.

## Limits and known gaps

* No Google or Microsoft sign-in: email and password with two-factor is enough for ten invited people, and an
  OAuth app would add a review process and another credential to protect.
* Rate limits are in memory and reset when the gateway restarts.
* Agents for different people run as the same operating-system user inside one container; isolation is by
  folder, key and the gateway's routing, not by OS sandboxing.
* The server fits about two running agents at once; more people means more waiting for a turn, not more memory.

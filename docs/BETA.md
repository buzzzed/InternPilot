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
writes a one-time setup link to a file only the service can read (never to the log):

```bash
ssh root@SERVER cat /srv/internpilot/data/.setup_link
```

Open it, choose your email and password, and add an authenticator app (your agent opens only after that). That
account owns the migrated data. The file is removed once the link is used.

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

## Health and alerts

Admin -> Health shows every area (website, agents, queue, applications, discovery, AI, spending, memory, storage,
backups, email, isolation) as working, needs attention, not working or unknown, with what to do. It is rechecked
every five minutes; a change is emailed to the administrator (held in Admin -> Email until SMTP is set up). Backups
report into it (`backup.sh`), as do restore drills (`restore-drill.sh`) and off-server copies
(`scripts/pull_backups.sh` on the owner's Mac).

## Email

Without SMTP settings, messages are held in Admin → Email: verification links are not emailed, and people
can still use their account. To send email, put these in `/srv/internpilot/.env` and redeploy:

```
INTERNPILOT_SMTP_HOST=...  INTERNPILOT_SMTP_PORT=587  INTERNPILOT_SMTP_USER=...  INTERNPILOT_SMTP_PASSWORD=...
INTERNPILOT_MAIL_FROM=InternPilot <beta@your-domain>
```

## Administrator rollout

Coordinate deployment with the owner present. The old INTERNPILOT_ADMIN_MFA switch has no effect.
Use the signed-in account's exact password and finish enrollment in the same session within ten minutes.
Restart setup if it expires. Save all eight recovery codes offline before leaving the screen. Check a new
login in a separate browser with a fresh code before closing the enrolled session. Remove the obsolete
environment setting after confirmation. Never send credentials, codes or the enrollment QR through chat.

Approving a request again returns the existing decision without resending credentials. If SMTP fails,
the first response contains a manual link. Confirm identity separately before marking an inbox verified.
Denying a request closes unused links. Account suspension remains a separate administrator action.

## Cost

Beta users share one daily limit per account across applications and recruiter research (UTC midnight).
The gateway checks the rolling 30-day platform limit and current account authorization before each paid
call. A private socket per agent serializes calls through usage recording. Deleted accounts contribute
only anonymous totals for up to 30 more days, which can temporarily overestimate platform spend.
Admission uses estimated input, maximum output and search costs. Provider invoices may differ.

Unknown totals stop paid calls. Check database availability and the gateway's unsettled_call timestamp.
If a call ended without confirmed accounting, reconcile the provider report against recorded spend
before clearing that marker under maintenance. Never assume an interrupted request cost zero.
Personal installations keep their existing research allowance.

## Limits and known gaps

* Rate limits are in memory and reset when the gateway restarts.
* **Isolation between accounts.** Each agent, and every browser it starts, runs inside a Landlock sandbox
  (`internpilot/sandbox.py`, Linux 5.13+, no root needed): it can write only its own folder, read the system, the
  app code, the public listing catalog and the model cache, and nothing else. Another account's folder, the
  gateway's accounts database, other agents' `/proc` (environment, memory) and signals to them are refused by the
  kernel, which also covers a browser exploit from a malicious job page. Each agent has its own virtual display with
  its own access cookie, and that display server runs in its own sandbox too; there is no shared display. The
  launcher stays behind as the agent's supervisor and kills everything it started when it ends, including processes
  that left its process group. The gateway never follows a link planted in an account folder (config, log, cookie
  files). Core dumps are off, single files are capped at 2 GB, and agents carry a higher out-of-memory score than
  the gateway. `scripts/isolation_check.py` proves this inside the production image (20 checks, 2026-12-13: all
  pass). The production compose file requires the sandbox: without Landlock, agents refuse to start rather than run
  unconfined, and Admin -> Health emails the owner.
* **Residual risks:** agents still share one OS user, `/dev/shm` (Chromium's shared memory; names are random), the
  catalog's shared-memory index file (a hostile agent could disrupt catalog reads for others, not read anything
  private) and the network (they can reach each other's loopback ports, which need a per-start secret, and the
  cloud metadata address). An agent can squat display numbers, so another person's "Open browser" may fail to
  start. Chromium's own sandbox stays off (it needs user namespaces Docker blocks); Landlock confines the whole
  browser instead.
* Capacity: see docs/LAUNCH_READINESS.md (measured). On the 1.6 GB server one agent plus the crawler fits
  comfortably; a background run waits when memory is short, and a visit makes background runs give way.

## Optional sign-in methods and owner automation

On HTTPS, register a passkey in Account after signing in. Protect the existing recovery path until a fresh device sign-in works. A user-verified passkey can open an already enrolled administrator account. Social sign-in alone cannot open a protected account.

For each provider, set both `INTERNPILOT_LOGIN_<PROVIDER>_ID` and `INTERNPILOT_LOGIN_<PROVIDER>_SECRET` only in the gateway environment. Register the exact HTTPS callback `/gw/signin/<provider>/callback` on the public origin. Use GOOGLE, MICROSOFT or LINKEDIN for the variable names and lowercase for the path. Enable OpenID Connect. Use separate login credentials from mailbox access. Google uses a [Web application client](https://console.cloud.google.com/auth/clients) with only `openid email`. Use the exact public origin plus `/gw/signin/google/callback` as the authorized redirect URI. Check `/gw/signin/options` after restarting the gateway. The Google button only appears when configured.

With an existing active, verified beta account, choose Continue with Google and select the matching address. Confirm the InternPilot password once to link it. Subsequent logins check the signed issuer and subject. Protected accounts normally require a fresh second factor on each Google sign-in. Restart from Sign in if confirmation expires or fails. Account can link a different Google address or unlink social accounts. Microsoft and LinkedIn require explicit linking from Account. No provider grants membership by email match or replaces invite registration.

For the opted-in administrator only, `INTERNPILOT_GOOGLE_OWNER_PIN` pins the current account ID, verified Gmail address and stored password hash (SHA-256 of the three values joined by a vertical bar, computed only on the host). For an already linked owner, `INTERNPILOT_GOOGLE_OWNER_LOGIN=on` accepts that Google identity and verified email directly into the workspace. Account and admin controls require a separate, rate-limited password confirmation that rotates the session. The first link still requires proof of control. Disable the flag to invalidate workspace-only sessions and return to device pairing. Password changes or resets invalidate the pin. Keep passkey and existing recovery access available before changing credentials. Never enable this using an address supplied by a tenant.

Only with explicit owner consent, set `INTERNPILOT_RESEARCH_OWNER` or `INTERNPILOT_RECEIPT_OWNER` to the active owner account ID. These defaults apply only to that administrator. Outreach can turn off automatic research. The second setting authorizes one targeted Gmail history pass. Remove it after the import. Never put secrets, account IDs or mailbox content in project records.

## Production address
Use https://internpilot.dev for sign-in, invitations and account links. Set `INTERNPILOT_DOMAIN` to the bare hostname and `INTERNPILOT_PUBLIC_URL` to the HTTPS origin. The Google web client must include `https://internpilot.dev/gw/signin/google/callback`. Keep the previous callback during rollback coverage.

`INTERNPILOT_SHORTCUT` accepts distinct, comma-separated DNS hostnames pointing to Caddy. Quote the entire value when using spaces so restore scripts can also load the environment. Recreate Caddy after changes. Only GET and HEAD redirect to the canonical site. Keep www and legacy addresses here. Before changing domains, verify alternative sign-in for passkey users. Sessions, remembered browsers and passkeys do not transfer to an unrelated domain.

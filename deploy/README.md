# Running InternPilot in the cloud

One small server runs everything: the agent, its browsers and the website. Caddy in front provides HTTPS, and
your laptop can be closed or off.

```
browser (any device) ──HTTPS──▶ Caddy :443 ──▶ gateway :8765 (accounts, invitations, admin)
                                                  ├─ one agent per person ─ /srv/internpilot/data/users/<id>/
                                                  │    (SQLite, profile, resume, receipts, secrets.enc)
                                                  └─ listing catalog ────── /srv/internpilot/data/catalog/
```

Since the invitation-only beta, the server runs the gateway described in `docs/BETA.md`: sign-in, invitations and
the admin dashboard in front of a separate agent for each person. The first start moves the single-user data into
the administrator's account and writes a one-time setup link to `/srv/internpilot/data/.setup_link`.

* **Server:** Ubuntu 24.04. The beta runs on 1 vCPU, 1.6 GB RAM (+5 GB swap) and 52 GB disk, with the app
  container capped at 1.4 GB (`INTERNPILOT_MEM_LIMIT=1400m`). An agent is ~0.5-0.6 GB once its local embedding model
  has run, plus ~0.2-0.4 GB per browser, so this size serves one active agent at a time comfortably (measured in
  `docs/LAUNCH_READINESS.md`). 2 vCPU / 4 GB is the recommended size for 10 active people.
* **Sign-in:** accounts by invitation only; the administrator needs a password plus an authenticator code. The
  first visit uses a single-use setup link. Only the website is public. The app's port is reachable only from Caddy.
* **Secrets:** API keys and mail sign-in tokens are stored in each account's `secrets.enc`, encrypted with a key
  derived from `INTERNPILOT_SECRET_KEY` for that account. That key lives only in `/srv/internpilot/.env` (root, mode 600) and in your Mac's
  Keychain.
* **Backups:** `deploy/backup.sh` makes an encrypted copy (gpg AES-256) every night at 03:30 UTC and before every
  deploy. It keeps 14 nightly and 6 pre-deploy copies. The backup key is never stored inside a backup: keep a copy
  of `/srv/internpilot/.backup_key` in your password manager, or losing the server loses every backup with it.
  `scripts/pull_backups.sh` (run on your Mac, weekly) copies the newest encrypted backups off the server, and
  `restore-drill.sh` proves the newest one restores (into a temporary folder, networking off, never the live data).
  Both report to Admin -> Health.
* **Deploys:** `deploy.sh release` makes a pre-deploy backup, starts the new version and waits for it to report
  healthy over HTTPS. If it doesn't within 4 minutes, the previous version comes back. If the database schema had
  already changed, the database is restored first.
* **"Open browser":** when a site needs a person (a verification check, a sign-in, an emailed code), the agent's
  browser tab streams into the website. You finish the step from any device and the agent continues on its own.

## First setup

1. Create the server (Ubuntu 24.04, 4 GB) and add your SSH public key. Then run:
   ```bash
   ssh root@SERVER 'bash -s' < deploy/server-setup.sh SERVER-IP-WITH-DASHES.sslip.io
   ```
   Use your own domain instead if you have one: point an A record at the server, then pass the domain name.
2. Copy the scripts and build the first version on the server:
   ```bash
   scp deploy/*.sh deploy/deploy-ssh root@SERVER:/srv/internpilot/bin/
   git archive --format=tar.gz HEAD | ssh root@SERVER /srv/internpilot/bin/deploy.sh build $(git rev-parse --short=12 HEAD)
   ```
3. Move your data. This only reads from your Mac. The data is verified on the server, and the copy arrives with
   live submission turned off:
   ```bash
   .venv/bin/python scripts/cloud_migrate.py root@SERVER
   ```
4. Release:
   ```bash
   ssh root@SERVER /srv/internpilot/bin/deploy.sh release $(git rev-parse --short=12 HEAD)
   ```
5. Open the setup link once, on any device. Choose a password and scan the code with an authenticator app:
   ```bash
   ssh root@SERVER 'python3 -c "import json;print(json.load(open(\"/srv/internpilot/data/.setup_token\"))[\"token\"])"'
   ```
   The link is `https://DOMAIN/setup?token=…`, and it stops working once it has been used.

## Updates

Push to `main`. After CI passes, `.github/workflows/deploy.yml` builds the image, sends it to the server and runs
`release`. This needs the `DEPLOY_HOST`, `DEPLOY_SSH_KEY` and `DEPLOY_KNOWN_HOSTS` repository secrets. The deploy
key can only run `deploy-ssh`, which accepts `load`, `release` and `status`. Manual equivalents:

```bash
ssh root@SERVER /srv/internpilot/bin/deploy.sh status
ssh root@SERVER /srv/internpilot/bin/deploy.sh rollback
ssh root@SERVER /srv/internpilot/bin/backup.sh manual
ssh root@SERVER /srv/internpilot/bin/restore.sh /srv/internpilot/backups/<file>.tar.gpg
ssh root@SERVER /srv/internpilot/bin/restore-drill.sh          # test the newest backup without touching live data
scripts/pull_backups.sh                                        # on your Mac: copy the newest backups off the server
```

Without GitHub Actions, the release gate is `scripts/release_gate.sh` (CI's checks on a clean export of the commit),
then the manual build/release above.

## AI provider

Every agent uses the provider named in `/srv/internpilot/.env`; change it there and redeploy, no code changes:

```
INTERNPILOT_LLM_PROFILE=anthropic     # or openai, gemini (tiers in internpilot/inference/models.yaml)
INTERNPILOT_LLM_FAILOVER=gemini       # optional: same-tier model from this provider while the first is down
ANTHROPIC_API_KEY=...                 # set the key for each provider you name
OPENAI_API_KEY=...
GEMINI_API_KEY=...
```

**Owner keys above are reserved for the administrator.** Other hosted accounts default to deterministic mode.
If you want to sponsor AI usage, create separate provider projects with their own billing limits and set
`INTERNPILOT_BETA_ANTHROPIC_API_KEY`, `INTERNPILOT_BETA_OPENAI_API_KEY` or `INTERNPILOT_BETA_GEMINI_API_KEY`
in the server environment. Values matching an owner key are ignored. Restart the gateway and agents after changes.
Managed accounts share a rolling limit of 120 paid starts per minute per gateway, with 20 per account.
Restarting the gateway resets that window. Existing daily and monthly spending checks still apply.
Admin -> Health -> AI shows which provider is in use
and which keys are present. Recruiter research uses the model's own web search on Anthropic; on OpenAI and Gemini it
searches with the person's Brave Search key and the model only chooses among those results.

## Gmail on the server

One Google OAuth client serves every account; each person signs in to their own inbox, and their token stays in their
own `secrets.enc`. Set it up once:

1. In the Google Cloud project: enable the Gmail API, then create a client of type **Web application** with the redirect
   URI `https://DOMAIN/api/mail/gmail/callback`. A "Desktop app" client can't be used here. Keep it separate from the
   client used for Continue with Google.
2. On your Mac, run `scripts/set_gmail_client.sh`. It asks for the client ID and secret, checks both with Google, stores
   them in `/srv/internpilot/.env` (`INTERNPILOT_GMAIL_CLIENT_ID`, `INTERNPILOT_GMAIL_CLIENT_SECRET`) and restarts the
   app. If either is missing or malformed, Gmail is off for everyone and agents still start.
3. Audience: in **Testing**, only listed test users can connect and Google ends each sign-in after 7 days. **Publish app**
   removes both limits, but people see Google's "unverified app" notice and the project is capped at 100 users in total
   until Google verifies it (`gmail.readonly` is a restricted scope, which also needs a security assessment).

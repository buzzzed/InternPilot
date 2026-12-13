# InternPilot launch readiness (controlled beta)

2026-12-13 · branch `claude/launch-readiness` · measured on the owner's Mac (arm64) and on the production server
(Vultr, Linux 7.3, 1 vCPU, 1.6 GB RAM), in throwaway containers that had no network and no production data. Raw
results are in `docs/benchmarks/` (`gateway-soak-*.json`, `release-gate-*.txt`).

**Verdict: ready for a small invited beta (about 5–10 people) once three things are done: this release is deployed,
the restore drill passes in production, and the owner finishes the four actions under "Blocks invitations".** Every
measured engineering criterion passes. What remains is a deploy, one drill, and owner setup: an AI key, email, MFA
and the backup key.

## Release criteria and results

| # | Criterion | Target | Result |
|---|---|---|---|
| 1 | Account isolation (kernel-enforced) | every check in `scripts/isolation_check.py` passes in the production image | **20/20 pass** (Landlock ABI 11): another account's files, the accounts database, other agents' `/proc` and signals, the owner's config, another person's display, and an escape via `setsid` are all blocked |
| 2 | Agent crash recovery | a killed agent is noticed, recorded and replaced on the next visit, with nothing leaked | **pass**: SIGKILL → back in 6.3 s (Linux) and 5.4 s (Mac); recorded as "stopped by the system (likely out of memory)" |
| 3 | Server restart | the gateway stops and starts cleanly and accounts resume | **pass**: stop 2.1 s with 0 processes left (Linux); back in 6.2 s |
| 4 | Interrupted applications are never lost or duplicated | resilience, worker and lifecycle suites | **pass**: 48 passed, 1 skipped (SIGKILL mid-run, SIGTERM wind-down, portal outage, expired session, each job submitted once under concurrency, daily cap under concurrency, an uncertain submission never retried) |
| 5 | Concurrent users | no cross-account data in responses; queued visits are served | **pass**: Mac 4 accounts with cap 2: 4/4 served, p50 65 s and max 126 s for a cold first start, 0 leaks. Linux 2 accounts with cap 1: 2/2 served, 0 leaks. Warm requests ≤ 0.02 s |
| 6 | Memory pressure | no gateway OOM; agents admitted by measured memory | **pass**: peak agent 212 MB (first pass, scoring), gateway 116 MB, lowest headroom 728 MB in the 1 GB test cap. Memory watchdog, crash backoff and admission are covered by tests |
| 7 | AI outages, no credit, rate limits | classified, shown to the owner, rules-only fallback | **pass**: errors classified as no_credit, rate_limited, unreachable, invalid_key, forbidden, outage; the Health card shows the cause and the fix (tests) |
| 8 | Discovery and matching for any engineering discipline | real public listings reach each synthetic student; ranking holds across fields | **pass with a limit**: all 7,923 public listings copied for every account. Ranking quality comes from `scripts/benchmark_matching.py` (15 disciplines, held-out NDCG@10 0.76, false exclusions 0%). Limit: a new account's first scoring pass is slow on 1 vCPU (about 1,300–1,600 of 7,923 scored after 2–3 minutes). The soak's top 5 were on-field for electrical but not yet for civil and biomedical, whose best matches had not been scored |
| 9 | Monitoring a non-technical owner can read | 12 health areas, each healthy / degraded / unavailable / unknown, with what to do; unknown never shown as healthy; no private data | **pass**: Admin → Health is the default admin tab, rechecked every 5 minutes, changes emailed (outbox until SMTP). Only counts and 6-character account references |
| 10 | Backups restorable | nightly encrypted backups, restore drill in isolation, off-server copy | **built, not yet run in production**: `restore-drill.sh` (network-off container, integrity, schema, secrets decrypt per account) and `pull_backups.sh` ship with the release image. They run after the deploy below |
| 11 | Quality gate | records, ruff, mypy, backend, web and extension suites on a clean export | **pass** at `4fe7461`: backend 600 passed, 6 skipped, 1 deselected (needs a display); web 63; extension 19. Changes after it: 70 targeted tests pass, and 19 Linux tests pass in the production image |
| 12 | Independent security review | no open high or medium finding | **pass after fixes**: 2 high and 3 medium findings fixed and tested (below); remaining residual risks are documented |

## Deployment status

* **Release image built on the server and verified:** `internpilot:a14d260b103b`. The isolation check passes 20/20 inside this image with nothing mounted, and the image includes the fail-closed compose setting and the restore drill.
* **Not released yet.** The release step (`deploy.sh release a14d260b103b`) was refused by this session's permission check, so production still runs `4517b2969429`. To ship, the owner (or a session they approve) runs:
  `ssh root@SERVER /srv/internpilot/bin/deploy.sh release a14d260b103b`
  It takes a pre-deploy backup and rolls back by itself if health checks fail. There is no schema change.
* **After it,** run on the server `bin/restore-drill.sh` and `docker exec internpilot-app-1 python scripts/isolation_check.py --browser`. Then run `scripts/pull_backups.sh` on the Mac and check that Admin → Health shows Backups and Isolation as working.

## What changed in this work

* **Isolation.**
  * Every agent, its browsers and its private display server run in a Landlock sandbox and can write only their own folder.
  * The launcher stays behind as a supervisor and kills everything the agent started.
  * The gateway never follows a link planted in an account folder.
  * The production compose file requires the sandbox: without it, agents refuse to start and the owner is emailed.
* **Reliability.**
  * Memory-admitted capacity: winding-down agents count, a visit makes background runs give way, and a runaway agent is stopped.
  * Repeated crashes pause that person's background runs for 30 minutes.
  * Scoring stops between batches on shutdown: a new account's first pass used to keep a shutdown waiting for over 2 minutes.
  * The gateway keeps the catalog's shared index present. Without this, an agent started while the crawler was idle could never read listings; found by the Linux soak.
* **Monitoring.**
  * Admin → Health: website, agents, queue, applications, discovery, AI, spending, memory, storage, backups, email and isolation, each with a plain-language status and what to do.
  * Alerts on change, on recovery and once a day while unresolved.
  * Agent activity and recent alerts.
* **Backups.**
  * Backups report their status to Health.
  * `deploy/restore-drill.sh` restores the newest backup into a temporary folder and checks it with the network off: integrity, schema and that every account's secrets decrypt.
  * `scripts/pull_backups.sh` keeps an off-server copy on the owner's Mac.
* **New-student experience.**
  * Explore explains an empty or low-match first visit and points to My Profile.
  * A paused agent is called out when you queue.
  * Every status has a next step, and status words are the same everywhere.
  * Confirm-email works without a mail server.
  * Settings and Diagnostics are readable on phones.
* **CI.** Docs-only pushes no longer start CI, and runs cancel their predecessor. `scripts/release_gate.sh` runs CI's checks locally on a clean export while GitHub Actions is blocked.

## Security review (independent, 2026-12-13)

Fixed:
1. The root backup job could be made to write through a planted link. It now writes to a fresh file and renames it, and never follows links.
2. An agent could leave a process outside its group and race the gateway's file writes. The launcher is now a subreaper that kills every descendant, and gateway file operations refuse links.
3. The catalog index rule followed links. Rules for single files now require a regular file.
4. Isolation could fail open silently. Compose now sets `require`, and isolation changes alert the owner.
5. The display server ran unconfined. It now runs in its own sandbox.
6. Agents could read the owner's legacy `config.yaml`. The code view is now an allowlist.
7. Agent-written values could break the Health page. Only known keys and types are accepted now.

Residual risks, accepted for a small beta and documented in `docs/BETA.md`:
* One OS user and a shared `/dev/shm`.
* The catalog index is writable by every agent, so one agent could disrupt catalog reads for the others (but read nothing private).
* No network policy: agents can reach loopback ports, which need a per-start secret, and the cloud metadata address.
* An agent can occupy display numbers, so another person's "Open browser" may fail.

## Supported capacity (measured on the current server)

* **One agent working at a time**, plus the crawler and the gateway, inside the 1.4 GB container cap.
* An agent idles at about 140–210 MB, but the owner's long-running agent holds 0.5–0.6 GB, mostly the local embedding model.
* A visit makes a background run give way. Other people's background runs take turns, so more people means more waiting, not more memory.
* **Comfortable for about 5–10 invited students.** Expect a first visit after signing up to take about 1–2 minutes (copying about 8,000 listings) and the first full scoring pass several minutes on 1 vCPU.
* For 10+ active students, a 2 vCPU / 4 GB server runs about 3 agents at once. That is a paid change, so it is the owner's decision.

## Owner actions

**Blocks invitations:**
1. **AI for beta users.** The production `.env` has no `ANTHROPIC_API_KEY`, so beta users get rules-only matching and no AI answers. The owner's own agent works through their own key (2026-12-13: 1,160 calls, 1,065 cached, $0.07). Add a key with credit and a spending limit. Admin → Health → AI shows this.
2. **Admin MFA.** Finish authenticator enrollment, save the recovery codes privately, and do a fresh sign-in.
3. **Email (SMTP).** Without it, invitations, password resets and alerts wait in Admin → Email. Health → Email shows "degraded".
4. **Backup key off the server.** Save `/srv/internpilot/.backup_key` in a password manager. Without it, off-server backups can't be decrypted.

**Soon:**
5. **GitHub billing.** Every Actions run since 2026-12-09 is refused with "recent account payments have failed or your spending limit needs to be increased". Until that is fixed, `scripts/release_gate.sh` is the gate.
6. **Off-server backups.** Run `scripts/pull_backups.sh` on the Mac weekly; a launchd job can do it.
7. **Capacity.** Decide whether to move to a 2 vCPU / 4 GB server before inviting more than about 10 people.

## Recommended next steps (engineering)
1. Precompute listing embeddings once in the catalog, so each agent doesn't load the embedding model (about 0.4 GB per agent). This is the biggest capacity gain available.
2. A network policy for agents: block the metadata address and other agents' ports. Run Chromium with `--disable-dev-shm-usage` so `/dev/shm` can be dropped from the sandbox.
3. Publish an immutable catalog snapshot for agents, so no agent can write the shared index.
4. UX items in files owned by the application-reliability session:
   * Needs Attention's empty state when the profile is incomplete or the agent is paused.
   * Applications tab labels and the "Applied" date on dry runs.

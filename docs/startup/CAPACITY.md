# Capacity for 25–50 beta testers (measured 2026-12-17)

Inputs are measured on the production server (1 vCPU, 1.6 GB RAM + 5 GB swap, app container capped at 1.4 GB) from
the one account it serves today (the owner's), read-only, over 2026-12-14 to 2026-12-17. Nobody else's usage exists
yet, so the per-person load below is a **model built from measured inputs, not a load test with 25–50 people**.

## Measured

| Input | Median | 90th percentile | n |
|---|---|---|---|
| Background run: agent start to scoring finished (copy catalog, score) | 27 s | 155 s | 185 runs |
| One application filled (dry run, any portal) | 14 s | 30 s | 216 |
| A person's visit (agent session, start to idle stop) | 16 min | 60 min | 56 sessions |
| App container memory, agent idle | 277 MB | | 1 sample |
| Agent with its local embedding model loaded (from LAUNCH_READINESS) | 0.5–0.6 GB | | |

Settings in force: `max_running_agents` 2, a background run per person every 6 hours (sooner with queued work),
15 applications per person per day at most.

## What limited it, and the fix (shipped in this change)

A background run held its agent slot for 15 minutes even though its work took under 3 minutes at p90. Agents now
leave a minute after their cycle finishes when nothing is queued and nobody opened their account meanwhile
(`CellManager.tick`, `cycle_done_at`; test `test_a_finished_background_run_frees_its_slot`).

Slot time per person per day (4 background runs + 15 applications; agent start-up taken as 20 s, not measured):

| | Median | p90 | People per slot (median / p90) |
|---|---|---|---|
| Before (15-minute hold) | 65 min | 78 min | 22 / 18 |
| After (cycle done + 60 s) | 11 min | 23 min | 135 / 62 |

## What that means for 25–50 testers

* **Background work fits on one slot after the fix**, for 50 people even at p90.
* **Visits are the real limit.** A person who opens InternPilot gets their own agent for the session (16 min median).
  With 2 slots and visits bunched in the evening, more than two people visiting at once wait for a slot ("server
  busy, try in a minute"); background runs already give way to visits.
* **Memory, not CPU, caps slots.** Two agents with the embedding model loaded (2 × 0.6 GB) plus the gateway and
  crawler sit at the 1.4 GB container cap, so the second slot depends on swap.

**Recommendation:** the current server is enough for about **25 testers** with occasional waiting at peak. For **50**,
move to 2 vCPU / 4 GB (3–4 slots without swap). That is a paid change and the owner's decision. The free engineering
step that helps most is precomputing listing embeddings in the shared catalog (about 0.4 GB less per agent).

## How to re-measure

Read-only, on the server (no load added):

```bash
ssh root@SERVER 'docker stats --no-stream'
```

and the per-account queries used here (applications `started_at`/`finished_at`; `events` "Autonomous mode started" to
"Scored N postings" and "Shutting down") against `/srv/internpilot/data/users/*/internpilot.db` opened with
`mode=ro`. Re-run once real testers have used it for a week; replace the model with their numbers.

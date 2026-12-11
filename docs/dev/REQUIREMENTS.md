# Product goal, preferences and requirements to preserve

## Goal
Get the candidate into the right internships with the least of their time: find postings independently, apply
only where they chose (or, opt-in, where the rules say), fill every form truthfully from verified facts, and stop
for the person only when a fact or a human check is genuinely theirs. Invitation-only beta for a few users.

## The user's preferences (how to work on this project)
- Truth over coverage: a blank or a question to the person beats a plausible guess. Never invent answers.
- Real submissions and recruiter messages only with explicit consent; `dry_run` stays on unless they say otherwise.
- Measured numbers only in records and reports; say what was not measured.
- Proportional engineering for a small beta: no infrastructure for its own sake; don't rewrite working code.
- Respect site terms: no Runway, no LinkedIn automation, no Workday scraping, no CAPTCHA bypass.
- Plain, specific writing in the candidate's own voice; no buzzwords (`responses.BANNED`, My Profile > Writing).

## Requirements to preserve (status and where they live)
| Requirement | Status | Where |
|---|---|---|
| Independent discovery without Runway | done | `agents/discovery.py`, `sources/ats_api.py`, `sources/community.py` |
| Automatic updates (discovery keeps running while applying is paused; boards on their own schedule) | done | `agents/supervisor.py`, `tests/test_discovery_engine.py` |
| Broad employer coverage incl. Microsoft | directory grows from config, community list and user adds; Microsoft and Workday-hosted employers arrive via the community list with direct links (their own sites are not queried) | `sources/employer_lookup.py` |
| Authentic logos incl. NVIDIA | employer-sourced logos; in progress in the Logos session | `internpilot/logos.py`, `tests/test_logos.py` |
| Personalized profiles, résumé-based completion, saved answers | done | My Profile (`dashboard/manage.py`, `web/src/pages/MyProfile.tsx`), `resumes.py`, `kb_answers` |
| Secure Outlook integration; application-specific email verification | read-only; Gmail live; Outlook waits on the school's admin consent; codes shown (never typed), erased after 60 min | `internpilot/mail/` |
| Accurate recruiter discovery and personalized outreach | done; code verifies every person the model proposes; the user sends | `internpilot/outreach/` |
| Invitation-only registration, admin controls, strict multi-user security | in progress (uncommitted gateway) | `internpilot/gateway/`, `internpilot/tenant.py` |
| Cloud-hosted execution | done for one person; multi-user in progress | `deploy/` |
| Warm ambient look: copper, champagne, sage green, warm charcoal | done (dashboard and extension) | `web/src`, `extension/static`, `docs/brand/` |

## Multi-user (rules every change must keep)
- Every memory read and write, cache, embedding search, worker and prompt belongs to exactly one person: in the
  beta that is guaranteed by one agent process and one data folder per person. Never add a cross-person cache,
  shared embedding table or shared prompt context; the shared catalog holds public postings only.
- A person can correct (edit a saved answer or profile field), invalidate (disable) and delete (saved answer,
  résumé version, whole profile export/delete in My Profile) what is remembered about them.
- Committed: `test_one_users_memory_is_invisible_to_another` (agent level). Uncommitted, landing with the gateway:
  per-person environment isolation and public-only catalog copies (`test_cell_environment_is_isolated`,
  `test_agent_copies_public_listings_only`, `test_agent_api_needs_a_session` in the gateway and catalog tests).

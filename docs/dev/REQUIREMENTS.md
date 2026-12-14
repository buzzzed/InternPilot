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
| Authentic logos incl. NVIDIA | verified sources implemented, coverage partial | `internpilot/logos.py`, `tests/test_logos.py` |
| Personalized profiles, résumé-based completion, saved answers | done | My Profile (`dashboard/manage.py`, `web/src/pages/MyProfile.tsx`), `resumes.py`, `kb_answers` |
| Secure Outlook integration; application-specific email verification | read-only; Gmail live; Outlook waits on the school's admin consent; codes shown (never typed), erased after 60 min | `internpilot/mail/` |
| Accurate recruiter discovery and personalized outreach | done; code verifies every person the model proposes; the user sends | `internpilot/outreach/` |
| Invitation-only registration, admin controls, strict multi-user security | built and deployed 2026-12-11; no invitations sent yet | `internpilot/gateway/`, `internpilot/tenant.py` |
| Cloud-hosted execution | done; multi-user beta deployed 2026-12-11 | `deploy/` |
| Rotating company logos, draggable Earth demo, split-flap statuses, particle airliner, private application globe, Explore, interactive fictional board and verified receipts | done (dashboard, public pages, brand marks, Chrome extension) | `web/src/index.css`, `web/src/gateway/departures.css`, `docs/brand/`, `extension/static/panel.css` |

## Public experience brief (2026-12-12)
- Audience and search intent. [Handshake](https://joinhandshake.com/network-trends/handshake-internships-index-2025/)
  describes growing competition. Student discussions flag [expired listings](https://www.reddit.com/r/EngineeringStudents/comments/1p9miwi/been_applying_for_weeks_is_this_internship_mess/)
  and [shared spreadsheets](https://www.reddit.com/r/EngineeringStudents/comments/1r9z158/public_spreadsheet_of_open_20262027_internships/).
  Design for both discipline + season searches and application tracking. These are qualitative signals, not conversion measurements.
- Positioning. [Simplify](https://simplify.jobs/) emphasizes automation and [Teal](https://www.tealhq.com/) offers tracking.
  Show a student why a specific project matters and where automation stops. Use plain language and labeled fictional data.
- Map. Home → field-specific demo → tracking, email and outreach → FAQ/privacy → request access.
  Returning users get direct sign-in and invite routes. Requests never create accounts. Keep accepted users’ app at /.
- Current direction (2026-12-13, 057). See [design](DESIGN.md). Retain application safeguards, keyboard navigation and reduced motion.
- Previous direction (superseded). Pick a dawn flight and one interactive narrative over a dashboard collage. The folded brand mark
  traces a short route. Preserve keyboard controls, reduced motion, readable mobile typography and no autoplay carousel.
  References: [Linear](https://linear.app/) product storytelling, [Raycast](https://www.raycast.com/) concise copy,
  [Framer](https://www.framer.com/workflows) workflow sequence, [Arc](https://uiarc.dev/) controls and
  [Magic UI](https://magicui.design/) accents. Keep implementation native to React and CSS.
- Previous identity (superseded, 2026-12-12, owner feedback: not the recognizable Claude-generated look). Aviation chart, not warm serif:
  Archivo display, no italics or gradient text, one flat orange reserved for the primary action, diamond waypoints,
  squared controls, hairlines over glow. Keep the dawn photo, flight path and glider (decision 048).

## Multi-user (rules every change must keep)
- Every memory read and write, cache, embedding search, worker and prompt belongs to exactly one person: in the
  beta that relies on one agent process and one data folder per person. Never add a cross-person cache,
  shared embedding table or shared prompt context; the shared catalog holds public postings only.
- A person can correct (edit a saved answer or profile field), invalidate (disable) and delete (saved answer,
  résumé version, whole profile export/delete in My Profile) what is remembered about them.
- Committed: `test_one_users_memory_is_invisible_to_another` (agent level). Gateway level:
  per-person environment isolation and public-only catalog copies (`test_cell_environment_is_isolated`,
  `test_agent_copies_public_listings_only`, `test_agent_api_needs_a_session` in the gateway and catalog tests).

# Product roadmap

"Your next internship. On autopilot." Other tools help students apply; InternPilot manages the search. We win
on outcomes per hour of the student's time, not on feature count. Prices and allowances are experiments until
costs and willingness to pay are measured. Status per item: `docs/startup/IMPLEMENTATION_STATUS.md`.
State words: done = implemented and tested; live = also deployed; blocked = waiting on the owner. Updated 2026-12-17.

## Principles that decide priority
1. Trust before autonomy: nothing is submitted, sent or claimed without the user's rule and evidence.
2. Deterministic first: profile facts, adapters and rules; models only where they add measurable quality.
3. Internship-specific: eligibility (class year, term, sponsorship), fresh postings, every engineering field.
4. Show the work: every action has a reason, evidence and an undo or a person to ask.
5. Affordable: target under $0.01 of inference per completed application; hard spend limits.

## Phase 1: foundation (in progress)
| Item | Acceptance criterion | State |
|---|---|---|
| Cost platform: provider registry, tiered router, atomic budgets, cost dashboard | concurrent workers cannot exceed a shared limit (test); every call in one ledger; admin sees cost per completed application | live (1b13e65); OpenAI/Gemini selectable (077, mocks only) |
| Essays write themselves | intervention on the 8-question benchmark ≤ 30% with factual accuracy 1.00; model run within $2.50 once credit is back | local 26%, model pending |
| Referrals | "Were you referred?" never guessed: Yes only for confirmed, No otherwise | done |
| Daily Flight Report | home page shows the day's and week's work from the database, estimates labelled | live |
| Credits and trial | completed applications consume, failures refund, one-time trial of 5, safe with concurrent workers | done (076) |
| Model benchmarks | measured pass and escalation rates within an owner-approved budget | blocked: budget and credit |
| CI restored | GitHub Actions green on SQLite and PostgreSQL | blocked on billing (owner) |

## Phase 2: core parity where it matters
| Item | Acceptance criterion | State |
|---|---|---|
| Per-job résumé tailoring with diff and version link to each application | every changed bullet traceable to a verified fact; the submitted file is stored with the application | done (078): coverage, PDF/DOCX, versions, hash-checked attachment; hand editor not built |
| Cover letter generation and upload on supported portals | grounded like essays; uploaded on Greenhouse/Lever/Ashby in the simulated portals | not started |
| Autopilot within the user's authorization rules | rules per field (score floor, portals, daily cap) with every existing gate kept | not started |
| ATS compatibility matrix (autofill / assisted / autonomous) shown in the product | only verified rows marked autonomous | not started |
| Extension: save job, match explanation, hand-off to agent | three flows covered by extension tests and one manual run | not started |

## Phase 3: differentiation
| Item | Acceptance criterion | State |
|---|---|---|
| Live agent timeline (which agent, stage, evidence, retries, outcome) | every consequential action in the audit log appears with reason and result | done: home timeline from the live stream |
| Recruiting outcome loop (response, interview, offer by company, role and résumé version) | per-user funnel from linked emails; no causal claims | done: by résumé version, score, portal; shown at n ≥ 10 |
| Early-application monitor (discovery → submit or queue time) | median time measured and shown in admin | partial: latency in the user's outcomes, not in admin |
| Optional daily/weekly Flight Report email | opt-in, unsubscribe link, no private data beyond counts and company names | done (079): daily, turned off in Account; blocked on SMTP |

## Phase 4: commercial readiness
Stripe test mode (Checkout, Billing, Portal, verified webhooks, idempotent credits), entitlement enforcement from
the cost branch, founder analytics (activation, WAU, conversion, MRR, contribution margin; actuals separate from
projections), draft privacy policy and terms for professional review. No live charges without the owner.

## Phase 5: validation and CREATE-X
25–50 Georgia Tech testers by invitation (capacity: `CAPACITY.md`, about 25 on the current server); 12-question discovery interviews (`CREATE_X_READINESS.md`); measure
time saved, accuracy, retention, willingness to pay $14.99; first 10 paying customers after billing is approved.
Apply to Startup Launch as soon as the dates are confirmed; do not wait for phase 6.

## Phase 6: expansion
Interview preparation, MCP server for assistants, PWA, university licensing, non-engineering categories.

## Not building
Workday or LinkedIn automation, unsolicited bulk outreach, CAPTCHA solving, "unlimited" AI plans, features a
competitor has that do not move outcomes for students (see `COMPETITIVE_ANALYSIS.md`, "Don't copy").

# Product roadmap

"Your next internship. On autopilot." Other tools help students apply; InternPilot manages the search. We win
on outcomes per hour of the student's time, not on feature count. Prices and allowances are experiments until
costs and willingness to pay are measured. Status per item: `docs/startup/IMPLEMENTATION_STATUS.md`.

## Principles that decide priority
1. Trust before autonomy: nothing is submitted, sent or claimed without the user's rule and evidence.
2. Deterministic first: profile facts, adapters and rules; models only where they add measurable quality.
3. Internship-specific: eligibility (class year, term, sponsorship), fresh postings, every engineering field.
4. Show the work: every action has a reason, evidence and an undo or a person to ask.
5. Affordable: target under $0.01 of inference per completed application; hard spend limits.

## Phase 1: foundation (in progress)
| Item | Acceptance criterion | State |
|---|---|---|
| Cost platform: provider registry, tiered router, atomic budgets, cost dashboard | concurrent workers cannot exceed a shared limit (test); every call in one ledger; admin sees cost per completed application | branch `claude/cost-platform` |
| Essays write themselves | intervention on the 8-question benchmark ≤ 30% with factual accuracy 1.00; model run within $2.50 once credit is back | local 26%, model pending |
| Referrals | "Were you referred?" never guessed: Yes only for confirmed, No otherwise | done |
| Daily Flight Report | home page shows the day's and week's work from the database, estimates labelled | done |
| CI restored | GitHub Actions green on SQLite and PostgreSQL | blocked on billing (owner) |

## Phase 2: core parity where it matters
| Item | Acceptance criterion |
|---|---|
| Per-job résumé tailoring with diff and version link to each application | every changed bullet traceable to a verified fact; the submitted file is stored with the application |
| Cover letter generation and upload on supported portals | grounded like essays; uploaded on Greenhouse/Lever/Ashby in the simulated portals |
| ATS compatibility matrix (autofill / assisted / autonomous) shown in the product | only verified rows marked autonomous |
| Extension: save job, match explanation, hand-off to agent | three flows covered by extension tests and one manual run |

## Phase 3: differentiation
| Item | Acceptance criterion |
|---|---|
| Live agent timeline (which agent, stage, evidence, retries, outcome) | every consequential action in the audit log appears with reason and result |
| Recruiting outcome loop (response, interview, offer by company, role and résumé version) | per-user funnel from linked emails; no causal claims |
| Early-application monitor (discovery → submit or queue time) | median time measured and shown in admin |
| Optional daily/weekly Flight Report email | opt-in, unsubscribe link, no private data beyond counts and company names |

## Phase 4: commercial readiness
Stripe test mode (Checkout, Billing, Portal, verified webhooks, idempotent credits), entitlement enforcement from
the cost branch, founder analytics (activation, WAU, conversion, MRR, contribution margin; actuals separate from
projections), draft privacy policy and terms for professional review. No live charges without the owner.

## Phase 5: validation and CREATE-X
25–50 Georgia Tech testers by invitation; 12-question discovery interviews (`CREATE_X_READINESS.md`); measure
time saved, accuracy, retention, willingness to pay $14.99; first 10 paying customers after billing is approved.
Apply to Startup Launch as soon as the dates are confirmed; do not wait for phase 6.

## Phase 6: expansion
Interview preparation, MCP server for assistants, PWA, university licensing, non-engineering categories.

## Not building
Workday or LinkedIn automation, unsolicited bulk outreach, CAPTCHA solving, "unlimited" AI plans, features a
competitor has that do not move outcomes for students (see `COMPETITIVE_ANALYSIS.md`, "Don't copy").

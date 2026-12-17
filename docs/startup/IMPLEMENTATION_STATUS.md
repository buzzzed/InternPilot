# Implementation status

Audited 2026-12-16 against `main` (e267505) and the open branches. "Verified" means tested end to end and,
where it says so, seen working on real data or production. Detail lives in `docs/dev/STATE.md`; this page is the
founder-level summary the CREATE-X and launch documents draw on. Update it when a row changes state.

## Where each requested document lives
| Requested | Canonical file | Notes |
|---|---|---|
| PRODUCT_ROADMAP | `docs/startup/PRODUCT_ROADMAP.md` | phases, priorities, acceptance criteria |
| COMPETITIVE_ANALYSIS | `docs/startup/COMPETITIVE_ANALYSIS.md` | sourced 2026-12-16 |
| AGENT_ARCHITECTURE | `docs/dev/ARCHITECTURE.md` | decisions 001–071; not duplicated |
| COST_ANALYSIS | `docs/benchmarks/cost-baseline.json`, `cost-projection.json` | measured $0.0141 AI per completed application on old routing; repriced $0.003 (Anthropic profile) |
| IMPLEMENTATION_STATUS | this file | |
| LAUNCH_READINESS | `docs/LAUNCH_READINESS.md` | operations, restore, isolation |
| CREATE_X_READINESS | `docs/startup/CREATE_X_READINESS.md` | deadlines unverified for 2027 |

## Operational and verified
| Capability | Evidence |
|---|---|
| Discovery over a verified employer directory (430 employers, 230 machine-readable), shared catalog, freshness, dedupe | `tests/test_discovery_engine.py`; live recall audit 2026-12-12 (SpaceX 13/13, NVIDIA 94%, Microsoft 89%) |
| Field-neutral matching across 19 engineering fields | `scripts/eval_matching.py` 2026-12-16: full rubric AUC 0.964 (core vs off-target), 0.940 (relevant vs off-target), NDCG 0.973 on 110 labels. The older 0.925 claim still holds |
| 17-state lifecycle, rule-checked transitions, submit write-ahead intents, duplicate guard, audit log | lifecycle and portal tests; one confirmed real Greenhouse submission |
| Dry-run filling on Greenhouse, Lever, Ashby (simulated + real dry runs), SmartRecruiters (simulated) | `tests/test_portals.py`, `scripts/benchmark_applications.py` |
| Human-attention queue with stop reasons; dashboard verification dialog (069) | `tests/test_dashboard_e2e.py`; deployed 59dd5ca |
| Gmail read-only inbox classification and matching to applications | real mailbox, `4995fbc` |
| Recruiter research and drafted outreach (user sends) | verified on 7 real companies; nothing sent automatically |
| Multi-tenant invitation beta: gateway, process per user, MFA, backups, restore drill, admin health | `docs/LAUNCH_READINESS.md`; production internpilot.dev |
| Confirmed referrals (Yes only where confirmed, No elsewhere, referrer from the profile) | `tests/test_audit_fixes.py`, `web/src/test/referralsReport.test.tsx`; demo at 375 px |
| Daily Flight Report (home page, 24 h / 7 d) | `tests/test_flight_report.py`; demo at 1280 and 375 px |

## Operational but insufficiently tested
| Capability | Gap |
|---|---|
| Autonomous essays (071) | local drafts only; no model benchmark (API credit exhausted 2026-12-16); not deployed |
| Live Auto Submit | 1 real submission; needs dozens of authorized runs before claiming reliability |
| SmartRecruiters | no real dry run yet |
| Chrome extension (autofill, side panel) | unit tests; no store listing, little real use |
| "Pick up where it stopped" recovery | not yet run on the owner's real database |

## Partially implemented
| Capability | State |
|---|---|
| Provider-agnostic inference, tiered router, atomic spend limits, plans/entitlements, admin cost dashboard | merged to main 57e82e9 (full suite 759 passed); not deployed; OpenAI/Gemini adapters tested against mocks only |
| Résumé workspace | versions, extraction and review exist; no tailoring per job, no DOCX/PDF export of a tailored copy |
| Cover letters | writer exists for outreach; no cover-letter upload path tested on portals |
| Live agent activity | SSE stream, activity state and remote view exist; no per-agent timeline view |

## Broken or blocked
| Item | Why |
|---|---|
| GitHub Actions CI | billing failure since 2026-12-09; the gate is the local full suite |
| Any model-backed feature | Anthropic credit exhausted; features fall back to deterministic paths and say so |
| Outlook mail | needs school admin consent |

## Missing (deliberate or not yet started)
| Item | Note |
|---|---|
| Workday automation | deliberate: Workday sites are not queried or automated |
| LinkedIn automation | deliberate: platform terms |
| Stripe billing | test-mode code done (075, `tests/test_billing.py`); needs the owner's Stripe test account, two prices and a webhook secret; live keys refused in code |
| Interview preparation agent | phase 6 |
| MCP server for assistants | phase 6 |
| Promptfoo / Langfuse / Sentry | evaluated as optional; the in-repo usage accounting and admin health cover current scale at no cost |

"""Price a measured workload under each provider profile and routing (decision 072). Offline, no model calls.

Input: a cost report (`scripts/cost_report.py --json`, default docs/benchmarks/cost-baseline.json), i.e. the real
token volumes per task from one account's llm_usage rows. For every profile in internpilot/inference/models.yaml it
re-prices those tokens with the router's start tier per task and an escalation chain
(P(reach the next tier) = --escalate, then --escalate2), and projects:

  - AI cost per completed application (application tasks: response, essay, resolve, form_plan, cover_letter)
  - all AI cost per completed application (matching, extraction and the rest included)
  - monthly operating cost and gross margin at 100 / 1,000 / 10,000 users (plan mix and usage are assumptions,
    printed with the result)

Quality is not measured here: escalation rates are assumptions until API credit allows a paid run. The paid run
(`scripts/benchmark_writing.py --model`) needs the owner's explicit budget. Prices come from the verified registry.

    .venv/bin/python scripts/benchmark_models.py [--report PATH] [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from internpilot.gateway.plans import PLANS  # noqa: E402
from internpilot.inference.registry import Registry  # noqa: E402
from internpilot.inference.router import BASELINE_DEFAULT, BASELINE_MODEL, policy  # noqa: E402
from internpilot.inference.types import Usage  # noqa: E402

APPLICATION = {"response", "essay", "resolve", "form_plan", "cover_letter"}
# Not production traffic: evaluation runs by the developer.
EXCLUDE = {"eval"}


def price_task(reg: Registry, model: str, row: dict) -> float:
    """Priced per average call (tiered long-context prices apply per request, not to a day's total)."""
    n = max(1, row["calls"])
    u = Usage(input_tokens=row["input"] // n, output_tokens=row["output"] // n,
              cache_read=row.get("cache_read", 0) // n)
    return reg.get(model).cost(u) * n


def project(reg: Registry, tiers: dict[int, str], rows: list[dict], e1: float, e2: float) -> dict[str, float]:
    out: dict[str, float] = {}
    for r in rows:
        if r["purpose"] in EXCLUDE:
            continue
        pol = policy(r["purpose"])
        reach, cost = 1.0, 0.0
        for i, t in enumerate(range(pol.tier, pol.max_tier + 1)):
            cost += reach * price_task(reg, tiers[t], r)
            reach *= e1 if i == 0 else e2
        out[r["purpose"]] = cost
    return out


def baseline(reg: Registry, rows: list[dict]) -> dict[str, float]:
    return {r["purpose"]: price_task(reg, BASELINE_MODEL.get(r["purpose"], BASELINE_DEFAULT), r)
            for r in rows if r["purpose"] not in EXCLUDE}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--report", default="docs/benchmarks/cost-baseline.json")
    ap.add_argument("--escalate", type=float, default=0.25, help="share of tier-1 answers that fail their check")
    ap.add_argument("--escalate2", type=float, default=0.20, help="share of tier-2 answers that fail theirs")
    ap.add_argument("--apps-per-user", type=float, default=40, help="completed applications per user per month")
    ap.add_argument("--mix", default="free:0.5,pro:0.4,power:0.1", help="plan mix of users")
    ap.add_argument("--server-usd", default="100:24,1000:180,10000:1500",
                    help="servers, storage and email per month at each user count (assumption)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    rep = json.loads(Path(a.report).read_text())
    rows, apps = rep["by_purpose"], rep["applications"]
    completed = max(1, apps["completed"])
    reg = Registry()
    base = baseline(reg, rows)
    measured = {r["purpose"]: r["usd"] for r in rows if r["purpose"] not in EXCLUDE}
    # Application spend tied to a job (the report's application_usd) is a share of the application tasks' spend;
    # projections keep that share.
    app_share = apps["application_usd"] / max(1e-9, sum(v for k, v in measured.items() if k in APPLICATION))
    mix = {k: float(v) for k, v in (x.split(":") for x in a.mix.split(","))}
    servers = {int(k): float(v) for k, v in (x.split(":") for x in a.server_usd.split(","))}
    revenue_per_user = sum(PLANS[p]["price_usd"] * w for p, w in mix.items())

    def summary(costs: dict[str, float]) -> dict:
        app = sum(v for k, v in costs.items() if k in APPLICATION) * app_share
        total = sum(costs.values())
        per_app = app / completed
        all_per_app = total / completed
        per_user = all_per_app * a.apps_per_user
        scale = {}
        for n, srv in servers.items():
            ai = per_user * n * sum(w * min(1, PLANS[p]["applications_month"] / a.apps_per_user)
                                    for p, w in mix.items())
            rev = revenue_per_user * n
            scale[n] = {"ai_usd": round(ai, 2), "server_usd": srv, "total_usd": round(ai + srv, 2),
                        "revenue_usd": round(rev, 2),
                        "gross_margin": round((rev - ai - srv) / rev, 4) if rev else None}
        return {"application_usd_per_completed": round(per_app, 5), "all_ai_usd_per_completed": round(all_per_app, 5),
                "by_task": {k: round(v, 4) for k, v in sorted(costs.items(), key=lambda x: -x[1])}, "at_scale": scale}

    out = {
        "source": a.report, "completed_applications": apps["completed"],
        "assumptions": {"escalate": a.escalate, "escalate2": a.escalate2, "apps_per_user_month": a.apps_per_user,
                        "plan_mix": mix, "server_usd_month": servers,
                        "note": "Escalation rates and usage are assumptions; token volumes and prices are measured "
                                "and verified. Excludes developer eval runs. Core-answer reuse and rules are not "
                                "credited, so per-application figures are upper-side."},
        "measured": summary(measured), "baseline_routing": summary(base),
        "profiles": {name: summary(project(reg, tiers, rows, a.escalate, a.escalate2))
                     for name, tiers in reg.profiles.items()},
    }
    if a.json:
        print(json.dumps(out, indent=1))
        return
    print(f"Workload: {a.report} ({apps['completed']} completed applications). {out['assumptions']['note']}")
    print(f"{'configuration':<22}{'app $/completed':>17}{'all AI $/completed':>20}"
          + "".join(f"{'margin @' + str(n):>15}" for n in servers))
    for name, s in [("measured (Dec)", out["measured"]), ("old routing", out["baseline_routing"]),
                    *out["profiles"].items()]:
        print(f"{name:<22}{s['application_usd_per_completed']:>17.5f}{s['all_ai_usd_per_completed']:>20.5f}"
              + "".join(f"{s['at_scale'][n]['gross_margin']:>15.1%}" for n in servers))


if __name__ == "__main__":
    main()

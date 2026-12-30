"""Cost reporting from the usage-accounting rows every model call writes (internpilot/llm.py -> llm_usage).

`account_report` reads one account's database (read-only, aggregates only, no prompts or answers) and returns
mergeable sums; `merge` adds accounts together; `finalize` derives rates, per-application costs, latency
percentiles, savings against the baseline routing, and estimated revenue and margin. The gateway's admin cost
dashboard and `scripts/cost_report.py` both use it, so there is one definition of every number.
"""
from __future__ import annotations

import sqlite3
import time
from collections import defaultdict
from typing import Any

from .inference.router import agent_of

FAILED = "(status LIKE 'error:%' OR status IN ('uncertain', 'refusal'))"
LATENCY_SAMPLE = 2000


def _cols(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts))


def account_report(con: sqlite3.Connection, since: float, user: str = "") -> dict[str, Any]:
    """Sums for one account since `since` (epoch seconds). Works on databases before migration 0013 (the new
    columns then read as unknown)."""
    s = _iso(since)
    cols = _cols(con, "llm_usage")
    has = {c: c in cols for c in ("provider", "tier", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens",
                                  "latency_ms", "status", "escalated", "validated", "baseline_usd", "attempt")}

    def col(name: str, default: str = "NULL") -> str:
        return f"COALESCE({name}, 0)" if has.get(name) else default

    status = "status" if has["status"] else "NULL"
    rows = con.execute(
        f"SELECT purpose, model, {('provider' if has['provider'] else 'NULL')}, "
        f"{('tier' if has['tier'] else 'NULL')}, substr(ts, 1, 10), COALESCE(cached, 0), {status}, "
        f"COUNT(*), COALESCE(SUM(cost_usd), 0), COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0), "
        f"SUM({col('cache_read_tokens', '0')}), SUM({col('cache_write_tokens', '0')}), "
        f"SUM({col('reasoning_tokens', '0')}), SUM({col('escalated', '0')}), "
        f"SUM({col('baseline_usd', '0')}) "
        f"FROM llm_usage WHERE ts >= ? GROUP BY 1, 2, 3, 4, 5, 6, 7", (s,)).fetchall()
    out: dict[str, Any] = {"users": {}, "rows": [], "latency": [], "apps": {}, "ops": defaultdict(int)}
    for (purpose, model, provider, tier, day, cached, st, n, usd, i, o, cr, cw, rs, esc, base) in rows:
        out["rows"].append({"purpose": purpose or "", "agent": agent_of(purpose or ""), "model": model or "",
                            "provider": provider or ("cache" if cached else "unknown"), "tier": tier, "day": day,
                            "cached": int(cached), "status": st or ("cached" if cached else "ok"), "n": int(n),
                            "usd": float(usd), "input": int(i), "output": int(o), "cache_read": int(cr or 0),
                            "cache_write": int(cw or 0), "reasoning": int(rs or 0), "escalated": int(esc or 0),
                            "baseline": float(base or 0)})
    if has["latency_ms"]:
        out["latency"] = [int(r[0]) for r in con.execute(
            "SELECT latency_ms FROM llm_usage WHERE ts >= ? AND latency_ms IS NOT NULL AND COALESCE(cached, 0) = 0 "
            "ORDER BY id DESC LIMIT ?", (s, LATENCY_SAMPLE))]
    # applications: attempted (started) and completed (submitted or filled in a dry run), once per job
    attempted = con.execute("SELECT COUNT(*) FROM applications WHERE started_at >= ?", (s,)).fetchone()[0]
    completed = con.execute("SELECT COUNT(DISTINCT job_id) FROM applications WHERE status IN ('submitted', "
                            "'dry_run_ok') AND COALESCE(finished_at, started_at) >= ?", (s,)).fetchone()[0]
    from .inference.router import POLICIES

    app_purposes = tuple(p for p, pol in POLICIES.items() if pol.application)
    marks = ",".join("?" * len(app_purposes))
    app_usd = con.execute(f"SELECT COALESCE(SUM(cost_usd), 0) FROM llm_usage WHERE ts >= ? AND job_id IS NOT NULL "
                          f"AND purpose IN ({marks})", (s, *app_purposes)).fetchone()[0]
    out["apps"] = {"attempted": int(attempted), "completed": int(completed), "usd": float(app_usd)}
    # routine operations and the tier that settled them (0 = no model)
    if "question_log" in _tables(con):
        for stage, n in con.execute("SELECT stage, COUNT(*) FROM question_log WHERE ts >= ? AND outcome = 'filled' "
                                    "GROUP BY stage", (s,)):
            out["ops"]["form_field:model" if stage == "llm" else "form_field:rules"] += int(n)
    if "op_counts" in _tables(con):
        for purpose, tier, n in con.execute("SELECT purpose, tier, SUM(n) FROM op_counts WHERE day >= ? "
                                            "GROUP BY purpose, tier", (s[:10],)):
            out["ops"][f"{purpose}:{'rules' if int(tier) == 0 else 'model'}"] += int(n)
    for r in out["rows"]:
        if r["purpose"] in ("resolve",):
            continue  # form fields are counted from question_log above
        if r["cached"] or r["status"] == "cached":
            out["ops"][f"{r['purpose']}:rules"] += r["n"]
        elif r["status"] in ("ok", None):
            out["ops"][f"{r['purpose']}:model"] += r["n"]
    total_usd = sum(r["usd"] for r in out["rows"])
    out["users"][user or "account"] = {"usd": total_usd, **out["apps"]}
    out["ops"] = dict(out["ops"])
    return out


def _tables(con: sqlite3.Connection) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def merge(reports: list[dict[str, Any]]) -> dict[str, Any]:
    m: dict[str, Any] = {"users": {}, "rows": [], "latency": [], "apps": defaultdict(float), "ops": defaultdict(int)}
    for r in reports:
        m["users"].update(r["users"])
        m["rows"] += r["rows"]
        m["latency"] += r["latency"]
        for k, v in r["apps"].items():
            m["apps"][k] += v
        for k, v in r["ops"].items():
            m["ops"][k] += v
    return m


def _pct(values: list[int], p: float) -> int | None:
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]


def finalize(m: dict[str, Any], now: float | None = None, revenue_month: float = 0.0,
             server_usd_month: float = 0.0, days: int = 30) -> dict[str, Any]:
    now = now or time.time()
    rows = m["rows"]
    paid = [r for r in rows if not r["cached"] and r["status"] != "cached"]

    def group(key: str) -> list[dict[str, Any]]:
        g: dict[Any, dict[str, Any]] = {}
        for r in rows:
            k = r[key] if r[key] is not None else "unknown"
            a = g.setdefault(k, {key: k, "usd": 0.0, "calls": 0, "cached": 0, "input": 0, "output": 0,
                                 "cache_read": 0, "reasoning": 0, "failed": 0})
            a["usd"] += r["usd"]
            if r["cached"] or r["status"] == "cached":
                a["cached"] += r["n"]
            else:
                a["calls"] += r["n"]
            if _failed(r["status"]):
                a["failed"] += r["n"]
            for t in ("input", "output", "cache_read", "reasoning"):
                a[t] += r[t]
        return sorted(({**a, "usd": round(a["usd"], 6)} for a in g.values()), key=lambda a: -a["usd"])

    usd = sum(r["usd"] for r in rows)
    calls = sum(r["n"] for r in paid)
    cached = sum(r["n"] for r in rows) - calls
    failed = [r for r in rows if _failed(r["status"])]
    wasted = [r for r in rows if r["status"] in ("invalid", "unparsed")]
    escalated = sum(r["escalated"] for r in rows)
    baseline = sum(r["baseline"] for r in rows if r["baseline"])
    actual_with_baseline = sum(r["usd"] for r in rows if r["baseline"])
    days_of = lambda n: sum(r["usd"] for r in rows if r["day"] >= _iso(now - n * 86400)[:10])  # noqa: E731
    apps = m["apps"]
    rules = sum(v for k, v in m["ops"].items() if k.endswith(":rules"))
    model_ops = sum(v for k, v in m["ops"].items() if k.endswith(":model"))
    tiers: dict[str, int] = defaultdict(int)
    for r in rows:
        if r["status"] == "ok" and not r["cached"]:
            tiers[str(r["tier"] if r["tier"] is not None else "unknown")] += r["n"]
    ai_month = days_of(30) * (30 / max(1, min(days, 30)))
    margin = None
    if revenue_month > 0:
        margin = round((revenue_month - ai_month - server_usd_month) / revenue_month, 4)
    lat = m["latency"]
    return {
        "window_days": days,
        "total_usd": round(usd, 4), "calls": calls, "cache_hits": cached,
        "cache_hit_rate": round(cached / (cached + calls), 4) if cached + calls else None,
        "escalations": escalated, "escalation_rate": round(escalated / calls, 4) if calls else None,
        "tokens": {k: sum(r[k] for r in rows) for k in ("input", "output", "cache_read", "cache_write", "reasoning")},
        "failed_requests": sum(r["n"] for r in failed), "failed_usd": round(sum(r["usd"] for r in failed), 6),
        "retry_and_escalation_usd": round(sum(r["usd"] for r in wasted) + sum(r["usd"] for r in failed), 6),
        "latency_ms": {"mean": round(sum(lat) / len(lat)) if lat else None, "p50": _pct(lat, 50),
                       "p95": _pct(lat, 95), "samples": len(lat)},
        "periods": {"today": round(days_of(1), 4), "7d": round(days_of(7), 4), "30d": round(days_of(30), 4)},
        "daily": [{"day": d, "usd": round(sum(r["usd"] for r in rows if r["day"] == d), 6)}
                  for d in sorted({r["day"] for r in rows})],
        "applications": {"attempted": int(apps["attempted"]), "completed": int(apps["completed"]),
                         "application_usd": round(apps["usd"], 4),
                         "completion_rate": round(apps["completed"] / apps["attempted"], 4) if apps["attempted"]
                         else None,
                         "usd_per_completed": round(apps["usd"] / apps["completed"], 5) if apps["completed"] else None,
                         "usd_per_attempted": round(apps["usd"] / apps["attempted"], 5) if apps["attempted"] else None,
                         "all_ai_usd_per_completed": round(usd / apps["completed"], 5) if apps["completed"] else None},
        "by_agent": group("agent"), "by_model": group("model"), "by_provider": group("provider"),
        "by_purpose": group("purpose"), "by_tier": group("tier"),
        "by_user": sorted(({"user": k, **{x: (round(y, 4) if isinstance(y, float) else y) for x, y in v.items()}}
                           for k, v in m["users"].items()), key=lambda u: -u["usd"]),
        "routine_ops": {"without_model": rules, "with_model": model_ops,
                        "share_without_model": round(rules / (rules + model_ops), 4) if rules + model_ops else None,
                        "by_kind": dict(sorted(m["ops"].items())), "model_answers_by_tier": dict(tiers)},
        "savings": {"baseline_usd": round(baseline, 4), "actual_usd": round(actual_with_baseline, 4),
                    "saved_usd": round(baseline - actual_with_baseline, 4),
                    "saved_share": round(1 - actual_with_baseline / baseline, 4) if baseline else None,
                    "note": "Baseline = the same tokens on the routing before decision 072 (writing on Opus), "
                            "without prompt caching. Work moved to rules is not counted, so this understates."},
        "revenue": {"estimated_month_usd": round(revenue_month, 2), "ai_month_usd": round(ai_month, 4),
                    "server_month_usd": round(server_usd_month, 2), "gross_margin": margin,
                    "note": "Provisional plan prices; nobody is charged."},
    }


def _failed(status: str | None) -> bool:
    return status is not None and (status.startswith("error:") or status in ("uncertain", "refusal"))

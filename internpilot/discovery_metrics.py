"""Discovery health, measured from the shared catalog (admin panel, scripts/audit_discovery.py).

Everything here is read from the catalog database through a read-only connection: employers and their last reads,
the sync log (employer_syncs), and the postings themselves. Nothing is estimated; a number that can't be measured is
None, not zero.
"""
from __future__ import annotations

import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

LISTED = "('internship', 'uncertain')"


def _ts(v: Any) -> datetime | None:
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def catalog_metrics(path: str | Path) -> dict[str, Any]:
    path = str(path)
    if not Path(path).exists():
        return {"available": False, "reason": "the catalog hasn't been built yet"}
    eng = create_engine(f"sqlite:///file:{path}?mode=ro&uri=true", connect_args={"uri": True})
    now = datetime.now(timezone.utc)
    day, week = (now - timedelta(days=1)).isoformat(), (now - timedelta(days=7)).isoformat()
    try:
        with eng.connect() as c:
            def q(sql: str, **kw: Any) -> list[dict[str, Any]]:
                return [dict(r._mapping) for r in c.execute(text(sql), kw)]

            emp = q("SELECT name, ats, tier, enabled, failures, internships, last_success_at, last_attempt_at, "
                    "last_error, flag FROM employers")
            live = [e for e in emp if e["enabled"]]
            syncs = q("SELECT ok, ms, not_modified, error FROM employer_syncs WHERE at > :d", d=day)
            jobs = q(f"SELECT status, kind, posted_at, discovered_at, closed_at, season FROM jobs "
                     f"WHERE kind IS NULL OR kind IN {LISTED} OR status = 'duplicate'")
            last = q("SELECT value FROM state WHERE key = 'discovery_last_success'")
    finally:
        eng.dispose()

    open_jobs = [j for j in jobs if j["status"] not in ("expired", "duplicate") and not j["closed_at"]]
    delays = []
    for j in jobs:
        p, d = _ts(j["posted_at"]), _ts(j["discovered_at"])
        if p and d and d.isoformat() > week and p <= d and (p.hour or p.minute):   # date-only posts can't be timed
            delays.append((d - p).total_seconds() / 60)
    ms = [s["ms"] for s in syncs if s["ms"]]
    by_tier: dict[str, dict[str, int]] = {}
    for e in live:
        t = by_tier.setdefault(e["tier"] or "standard", {"employers": 0, "with_internships": 0, "failing": 0})
        t["employers"] += 1
        t["with_internships"] += (e["internships"] or 0) > 0
        t["failing"] += (e["failures"] or 0) > 0
    stale_min = (time.time() - float(last[0]["value"])) / 60 if last and last[0]["value"] else None
    ok = sum(1 for s in syncs if s["ok"])
    flags = []
    if stale_min is None or stale_min > 180:
        flags.append("catalog not refreshed in the last 3 hours")
    if syncs and ok / len(syncs) < 0.9:
        flags.append(f"sync success {100 * ok / len(syncs):.0f}% in 24 h (below 90%)")
    prio_fail = [e["name"] for e in live if e["tier"] == "priority" and (e["failures"] or 0) > 0]
    if prio_fail:
        flags.append("priority employers failing: " + ", ".join(prio_fail[:8]))
    errors: dict[str, int] = {}
    for e in live:
        if (e["failures"] or 0) > 0 and e["last_error"]:
            k = str(e["last_error"])[:80]
            errors[k] = errors.get(k, 0) + 1
    return {
        "available": True, "as_of": now.isoformat(),
        "minutes_since_last_pass": round(stale_min, 1) if stale_min is not None else None,
        "employers": {"monitored": len(live), "disabled": len(emp) - len(live),
                      "with_internships": sum(1 for e in live if (e["internships"] or 0) > 0),
                      "never_read": sum(1 for e in live if not e["last_success_at"]),
                      "failing": sum(1 for e in live if (e["failures"] or 0) > 0),
                      "flagged": [{"name": e["name"], "flag": e["flag"]} for e in live if e["flag"]][:30],
                      "by_tier": by_tier,
                      "by_platform": {a: sum(1 for e in live if e["ats"] == a) for a in sorted({e["ats"] for e in live})}},
        "syncs_24h": {"total": len(syncs), "ok": ok, "success_rate": round(ok / len(syncs), 3) if syncs else None,
                      "not_modified": sum(1 for s in syncs if s["not_modified"]),
                      "median_ms": statistics.median(ms) if ms else None, "worst_ms": max(ms) if ms else None},
        "internships": {"open": len(open_jobs),
                        "uncertain_kind": sum(1 for j in open_jobs if j["kind"] == "uncertain"),
                        "new_24h": sum(1 for j in jobs if (j["discovered_at"] or "") > day and j["status"] != "duplicate"),
                        "published_24h": sum(1 for j in jobs if (j["posted_at"] or "") > day),
                        "duplicate_rate": round(sum(1 for j in jobs if j["status"] == "duplicate") / len(jobs), 3)
                        if jobs else None,
                        "expired_rate": round(sum(1 for j in jobs if j["status"] == "expired") / len(jobs), 3)
                        if jobs else None,
                        "by_season": _top([j["season"] or "unstated" for j in open_jobs], 8)},
        "discovery_delay_minutes": {"n": len(delays), "median": _pct(delays, 0.5), "p90": _pct(delays, 0.9),
                                    "worst": max(delays) if delays else None,
                                    "note": "employer publication time to discovery, for postings whose source "
                                            "gives a time of day (7 days)"},
        "source_errors": [{"error": k, "employers": v}
                          for k, v in sorted(errors.items(), key=lambda kv: -kv[1])[:10]],
        "ai_cost_usd": 0.0,
        "regressions": flags,
    }


def _top(xs: list[str], n: int) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in xs:
        out[x] = out.get(x, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1])[:n])


def directory_coverage() -> dict[str, Any]:
    """The verified employer directory (sources/employers.yaml): how many employers, by industry and support."""
    from .sources import directory

    emps = directory.load()
    by_ind: dict[str, dict[str, int]] = {}
    for e in emps:
        d = by_ind.setdefault(e.industry or "other", {"employers": 0, "supported": 0})
        d["employers"] += 1
        d["supported"] += bool(e.supported)
    return {"employers": len(emps), "supported": sum(1 for e in emps if e.supported),
            "unsupported": sum(1 for e in emps if not e.supported),
            "priority": sum(1 for e in emps if e.tier == "priority"),
            "by_industry": dict(sorted(by_ind.items(), key=lambda kv: -kv[1]["employers"]))}

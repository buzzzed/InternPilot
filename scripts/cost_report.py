"""Cost report for one account database (read-only, aggregates only): the numbers the admin cost dashboard shows.

    .venv/bin/python scripts/cost_report.py --db data/internpilot.db --days 30 [--json]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from internpilot.costs import account_report, finalize, merge  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/internpilot.db")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--since", help="ISO date; overrides --days")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    since = time.time() - a.days * 86400
    if a.since:
        since = time.mktime(time.strptime(a.since, "%Y-%m-%d")) - time.timezone
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    rep = finalize(merge([account_report(con, since)]), days=a.days)
    if a.json:
        print(json.dumps(rep, indent=2))
        return
    ap_ = rep["applications"]
    print(f"AI spend: ${rep['total_usd']:.4f} over {rep['calls']} model calls, {rep['cache_hits']} cache hits "
          f"(hit rate {rep['cache_hit_rate']}), escalations {rep['escalations']}")
    print(f"Applications: {ap_['attempted']} attempted, {ap_['completed']} completed; application AI "
          f"${ap_['application_usd']:.4f} -> per completed {ap_['usd_per_completed']}, per attempted "
          f"{ap_['usd_per_attempted']}; all AI per completed {ap_['all_ai_usd_per_completed']}")
    ro = rep["routine_ops"]
    print(f"Routine operations without a model: {ro['without_model']} of {ro['without_model'] + ro['with_model']} "
          f"({ro['share_without_model']})")
    for r in rep["by_purpose"]:
        print(f"  {r['purpose']:<20} calls {r['calls']:>5}  cached {r['cached']:>4}  ${r['usd']:.4f}")
    for r in rep["by_model"]:
        print(f"  {r['model']:<20} calls {r['calls']:>5}  in {r['input']:>9}  out {r['output']:>8}  ${r['usd']:.4f}")


if __name__ == "__main__":
    main()

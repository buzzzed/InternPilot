"""Validation on real portals without submitting anything.

Copies your database to a scratch directory, picks the best-scoring queued postings per ATS, and fills each
application in dry-run mode: the form is completed and screenshotted, Submit is never clicked. Reports per
application: outcome, fields filled, open questions, duration, and the LLM tokens and cost it took (measured from
the copy's llm_usage table). Your real database is only read.

    python scripts/dry_run_check.py --per-ats 2 [--no-llm] [--out docs/benchmarks/phase7-real-dry-run.json]

The JSON keeps aggregates and ATS names only: no company names, answers or personal data.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from internpilot.config import load_settings  # noqa: E402
from internpilot.container import build  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--per-ats", type=int, default=2)
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    s = load_settings(a.config)
    if "://" in s.db_path:
        raise SystemExit("this check copies a SQLite database; point it at one")
    tmp = Path(tempfile.mkdtemp(prefix="ip-dryrun-"))
    src = sqlite3.connect(f"file:{s.db_path}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp / "copy.db")
    src.backup(dst)  # consistent copy even if the agent is running
    src.close()
    dst.close()
    s.db_path = str(tmp / "copy.db")
    s.forced["dry_run"] = True  # never submit, whatever config.yaml says
    if a.no_llm:
        s.forced["llm_off"] = True
    s.apply_forced()
    assert s.application.dry_run
    # Receipts and generated files go to the scratch copy, not your data folder.
    for name in ("profile.yaml", "resume.pdf", "storage_state.json"):
        p = Path(s.data_dir) / name
        if p.exists():
            shutil.copy(p, tmp / name)
    s.profile_path = str(tmp / "profile.yaml") if (tmp / "profile.yaml").exists() else s.profile_path
    if (tmp / "resume.pdf").exists():
        s.application.resume_path = str(tmp / "resume.pdf")
    s.data_dir = str(tmp)

    c = build(s)
    picked = []
    for ats in ("greenhouse", "lever", "ashby"):
        js = [j for j in c.db.list_jobs(status=["queued_review", "queued_auto"], limit=500) if j.ats == ats]
        picked += sorted(js, key=lambda j: -(j.score or 0))[: a.per_ats]

    rows = []
    for job in picked:
        u0 = _usage(tmp / "copy.db")
        t0 = time.perf_counter()
        app = c.application.apply(job, submit=False)
        dt = time.perf_counter() - t0
        u1 = _usage(tmp / "copy.db")
        rows.append({"ats": job.ats, "status": app.status.value, "fields_filled": len(app.answers or {}),
                     "open_questions": c.db.open_question_count(job.id), "seconds": round(dt, 1),
                     "llm_calls": u1["n"] - u0["n"], "cached_calls": u1["h"] - u0["h"],
                     "input_tokens": u1["i"] - u0["i"], "output_tokens": u1["o"] - u0["o"],
                     "cost_usd": round(u1["c"] - u0["c"], 5), "by_model": _diff(u0["by"], u1["by"])})
        print(json.dumps(rows[-1]), flush=True)
    c.browser.stop()

    done = [r for r in rows if r["status"] in {"dry_run_ok", "needs_input"}]
    res = {"applications": len(rows), "llm": "off" if a.no_llm else "on",
           "outcomes": {k: sum(1 for r in rows if r["status"] == k) for k in {r["status"] for r in rows}},
           "mean_seconds": round(statistics.mean(r["seconds"] for r in rows), 1) if rows else None,
           "mean_fields_filled": round(statistics.mean(r["fields_filled"] for r in done), 1) if done else None,
           "total_cost_usd": round(sum(r["cost_usd"] for r in rows), 4),
           "cost_per_application_usd": round(sum(r["cost_usd"] for r in rows) / len(rows), 4) if rows else None,
           "tokens_per_application": {"input": round(sum(r["input_tokens"] for r in rows) / max(1, len(rows))),
                                      "output": round(sum(r["output_tokens"] for r in rows) / max(1, len(rows)))},
           "rows": rows}
    print(json.dumps({k: v for k, v in res.items() if k != "rows"}, indent=2))
    if a.out:
        Path(a.out).write_text(json.dumps(res, indent=2) + "\n")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


def _usage(db: Path) -> dict:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    i, o, c, n, h = con.execute("SELECT COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0), "
                                "COALESCE(SUM(cost_usd),0), COUNT(*), COALESCE(SUM(cached),0) FROM llm_usage").fetchone()
    by = {f"{m}/{p}": [k, ii, oo] for m, p, k, ii, oo in con.execute(
        "SELECT model, purpose, COUNT(*), SUM(input_tokens), SUM(output_tokens) FROM llm_usage GROUP BY model, purpose")}
    con.close()
    return {"i": i, "o": o, "c": c, "n": n, "h": h, "by": by}


def _diff(a: dict, b: dict) -> dict:
    out = {}
    for k, v in b.items():
        w = a.get(k, [0, 0, 0])
        d = [v[0] - w[0], v[1] - w[1], v[2] - w[2]]
        if d[0]:
            out[k] = {"calls": d[0], "input_tokens": d[1], "output_tokens": d[2]}
    return out


if __name__ == "__main__":
    raise SystemExit(main())

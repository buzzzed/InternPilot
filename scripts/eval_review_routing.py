"""Compare eligibility-review quality across models and prompt compression on real postings.

    python scripts/eval_review_routing.py

Ground truth: postings the deterministic rules reject for a verified mandatory requirement (graduation date,
graduate-only) are labeled ineligible; postings in the review queue are labeled eligible. Reports per-arm
accuracy, agreement with the Opus/full-context arm, measured cost, and latency. Aggregates only.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from internpilot.agents.matching import LLMReview, ScoreResult  # noqa: E402
from internpilot.config import load_settings  # noqa: E402
from internpilot.container import build  # noqa: E402

ARMS = [("opus/full", "claude-opus-5-5", False), ("opus/compressed", "claude-opus-5-5", True),
        ("haiku/compressed", "claude-haiku-5-5", True)]


def main() -> int:
    s = load_settings("config.yaml")
    s.llm.cache = False
    c = build(s)
    ineligible = [j for j in c.db.list_jobs(status="rejected", limit=2000)
                  if any(k in (j.explanation or "") for k in ("must graduate by", "requires a graduate program"))
                  and len(j.description) > 1500][:6]
    eligible = [j for j in c.db.list_jobs(status="queued_review", limit=2000) if len(j.description) > 1500][:10]
    labeled = [(j, False) for j in ineligible] + [(j, True) for j in eligible]
    results: dict[str, list] = {a[0]: [] for a in ARMS}
    for name, model, comp in ARMS:
        c.llm.cfg.routes["eval"] = model
        before = c.db.cost_today()
        t0 = time.time()
        for j, _ in labeled:
            prompt = c.matching.review_prompt(j, ScoreResult(j.score or 70.0, j.score_breakdown or {}), compress=comp)
            try:
                r = c.llm.structured("eval", prompt, LLMReview, effort="low", max_tokens=3000)
                results[name].append((r.eligible, r.adjustment))
            except Exception as e:  # noqa: BLE001
                print(name, "error", type(e).__name__, str(e)[:120])
                results[name].append((None, 0))
        spent = c.db.cost_today() - before
        acc = sum(1 for (e, _), (_, truth) in zip(results[name], labeled, strict=False) if e == truth)
        agree = sum(1 for x, y in zip(results[name], results["opus/full"], strict=False) if x[0] == y[0])
        tn = sum(1 for (e, _), (_, t) in zip(results[name], labeled, strict=False) if not t and e is False)
        print(f"{name:17} accuracy {acc}/{len(labeled)}  catches ineligible {tn}/{len(ineligible)}  "
              f"agrees with opus/full {agree}/{len(labeled)}  cost ${spent:.4f} (${spent / len(labeled):.5f}/review)  "
              f"{(time.time() - t0) / len(labeled):.1f}s/review")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

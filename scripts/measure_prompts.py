"""Measure prompt-compression savings with the free token-counting endpoint (no generation, no cost).

    python scripts/measure_prompts.py --n 40
    python scripts/measure_prompts.py --n 40 --budgets

Builds the matching-review and open-answer prompts for real postings in your local database twice (full
context vs compressed) and counts their exact input tokens. With --budgets, counts the prompts as sent (compressed,
plus the outreach draft) against each task's context budget (llm.CONTEXT_BUDGETS) and the local estimate the
runtime check uses. Prints aggregates only.
"""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from internpilot.agents.matching import ScoreResult  # noqa: E402
from internpilot.config import load_settings  # noqa: E402
from internpilot.container import build  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--budgets", action="store_true", help="tokens as sent vs each task's context budget")
    a = ap.parse_args()
    s = load_settings(a.config)
    c = build(s)
    if c.llm is None:
        print("needs ANTHROPIC_API_KEY (token counting is free)")
        return 1
    if a.budgets:
        return budgets(c, a.n)
    jobs = [j for j in c.db.list_jobs(status=["queued_review", "queued_auto", "submitted", "needs_input", "skipped"],
                                      limit=2000) if len(j.description) > 1500][: a.n]
    rows = {"review": ([], []), "answer": ([], [])}
    for j in jobs:
        res = ScoreResult(70.0, {"skills": 20.0})
        q = f"Why are you interested in this role at {j.company}?"
        for kind, build_prompt, purpose in (
                ("review", lambda comp, j=j, res=res: c.matching.review_prompt(j, res, compress=comp), "matching"),
                ("answer", lambda comp, q=q, j=j: c.responses.answer_prompt(q, j, compress=comp), "response")):
            full = c.llm.count_tokens(build_prompt(False), purpose)
            comp = c.llm.count_tokens(build_prompt(True), purpose)
            if full and comp:
                rows[kind][0].append(full)
                rows[kind][1].append(comp)
    for kind, (full, comp) in rows.items():
        model = c.llm.model_for("matching" if kind == "review" else "response")
        print(f"{kind:7} n={len(full):3}  mean tokens {statistics.mean(full):7.0f} -> {statistics.mean(comp):6.0f}  "
              f"({100 * (1 - sum(comp) / sum(full)):.0f}% fewer)  median {statistics.median(full):.0f} -> "
              f"{statistics.median(comp):.0f}  [counted on {model}]")
    return 0


def budgets(c, n: int) -> int:  # noqa: ANN001
    """Tokens of each task's prompt as the runtime sends it, against llm.CONTEXT_BUDGETS and the local estimate."""
    from internpilot.llm import CONTEXT_BUDGETS, SYSTEM_PROMPT, estimate_tokens
    from internpilot.outreach.writer import Writer

    jobs = [j for j in c.db.list_jobs(status=["queued_review", "queued_auto", "submitted", "needs_input", "skipped"],
                                      limit=2000) if len(j.description) > 1500][:n]
    writer = Writer(c.profile, c.llm, c.db)
    builders = {
        "matching": lambda j: c.matching.review_prompt(j, ScoreResult(70.0, {"skills": 20.0}), compress=True),
        "response": lambda j: c.responses.answer_prompt(f"Why are you interested in this role at {j.company}?", j,
                                                        compress=True),
        "outreach": lambda j: writer.prompt(recruiter="Alex Recruiter", title="University Recruiter",
                                            company=j.company, job=j, applied=True, guidance="", channel="linkedin_message"),
    }
    for purpose, build_prompt in builders.items():
        counted, est = [], []
        for j in jobs:
            p = build_prompt(j)
            t = c.llm.count_tokens(p, purpose)
            if t:
                counted.append(t)
                est.append(estimate_tokens(SYSTEM_PROMPT + p))
        if not counted:
            continue
        over = sum(1 for t in counted if t > CONTEXT_BUDGETS[purpose])
        print(f"{purpose:9} n={len(counted):3}  counted mean {statistics.mean(counted):6.0f} max {max(counted):6}  "
              f"estimate mean {statistics.mean(est):6.0f} max {max(est):6}  budget {CONTEXT_BUDGETS[purpose]:6}  "
              f"over budget {over}  [counted on {c.llm.model_for(purpose)}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

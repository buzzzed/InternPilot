"""Multi-discipline matching benchmark: old matcher vs current, per discipline (no AI calls, no cost).

    python scripts/benchmark_matching.py [--semantic] [--split all|dev|heldout] [--json out.json]

Inputs (local, not committed: they hold employers' posting text):
  data/eval/discipline_postings.json            real internship postings sampled across fields
  data/eval/discipline_postings_synthetic.json  synthetic postings for fields with few real ones
  data/eval/discipline_labels.json              independent labels: per-major grade 0/1/2 and the posting's
                                                mandatory eligibility facts, written by a separate reviewer
                                                who never saw the scoring code
Profiles: profiles/benchmark/*.yaml (synthetic, committed).

Metrics per profile: NDCG@10 (graded), P@10 (grade >= 1), R@20 (grade 2), false exclusions (a fitting, eligible
posting rejected or held below the review line), eligibility accuracy (rejected vs the labels' mandatory facts),
consistency (same score twice), latency. "dev" postings may be looked at while tuning; "heldout" never are.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from internpilot.agents.matching import MatchingAgent  # noqa: E402
from internpilot.agents.profile import CandidateProfile, ProfileAgent  # noqa: E402
from internpilot.classify import classify  # noqa: E402
from internpilot.config import Settings  # noqa: E402
from internpilot.db import Database  # noqa: E402
from internpilot.models import Job  # noqa: E402

EVAL = ROOT / "data" / "eval"
PROFILE_MAJOR = {"mechanical_freshman_no_experience": "mechanical", "electrical_masters": "electrical",
                 "civil_transfer": "civil"}


def load_postings(split: str) -> tuple[list[Job], dict]:
    labels = json.loads((EVAL / "discipline_labels.json").read_text())
    labels.pop("_about", None)
    rows = json.loads((EVAL / "discipline_postings.json").read_text())
    syn = EVAL / "discipline_postings_synthetic.json"
    if syn.exists():
        rows += json.loads(syn.read_text())
    jobs = []
    for r in rows:
        if r["id"] not in labels or (split != "all" and r.get("split") != split):
            continue
        j = Job(id=r["id"], source="benchmark", company=r["company"], title=r["title"], location=r["location"] or "",
                description=r["description"], apply_url=f"https://example.invalid/{r['id']}")
        c = classify(j.title, j.description)
        j.kind, j.kind_confidence, j.season = c.kind, c.confidence, c.season or ""
        jobs.append(j)
    return jobs, labels


def should_reject(lab: dict, prof: CandidateProfile) -> bool:
    """Ineligible by the labels' mandatory facts and the profile's own stated facts (unknown is never a no)."""
    cur = next((e for e in prof.education if e.current), prof.education[-1])
    grad = re.search(r"master|phd|doctor", (cur.degree or "").lower()) is not None
    if not lab.get("is_internship", True):
        return True
    if lab.get("degree_level") == "grad_only" and not grad:
        return True
    w = lab.get("grad_window")
    if w and cur.grad_year and not ((w[0] or 0) <= cur.grad_year <= (w[1] or 9999)):
        return True
    g = lab.get("min_gpa")
    if g and re.match(r"^\d\.\d+$", str(cur.gpa or "")) and float(cur.gpa) < float(g):
        return True
    wa = prof.work_authorization
    if lab.get("us_citizen_required") and wa.us_citizen is False:
        return True
    return lab.get("clearance_required") == "active" and wa.has_clearance is False


def dcg(rels: list[int]) -> float:
    return sum((2 ** r - 1) / math.log2(i + 2) for i, r in enumerate(rels))


def evaluate(agent, jobs: list[Job], labels: dict, major: str, prof: CandidateProfile, review: int) -> dict:
    t0 = time.perf_counter()
    res = {j.id: agent.score(j, use_llm=False) for j in jobs}
    ms = (time.perf_counter() - t0) * 1000 / max(1, len(jobs))
    again = {j.id: agent.score(j, use_llm=False).score for j in jobs[:30]}
    drift = max((abs(again[k] - res[k].score) for k in again), default=0.0)

    def grade(j):
        lab = labels[j.id]
        return 0 if should_reject(lab, prof) else int(lab["grades"].get(major, 0))

    def rejected(r):
        return bool(getattr(r, "rejections", None))

    ranked = sorted(jobs, key=lambda j: (not rejected(res[j.id]), res[j.id].score), reverse=True)
    rels = [grade(j) for j in ranked]
    ideal = sorted(rels, reverse=True)
    ndcg = dcg(rels[:10]) / dcg(ideal[:10]) if dcg(ideal[:10]) else 0.0
    p10 = sum(r >= 1 for r in rels[:10]) / 10
    n2 = sum(r == 2 for r in rels)
    r20 = sum(r == 2 for r in rels[:20]) / n2 if n2 else float("nan")
    fitting = [j for j in jobs if grade(j) >= 1]
    excluded = [j for j in fitting if rejected(res[j.id])]
    hidden = [j for j in fitting if rejected(res[j.id]) or res[j.id].score < review]
    agree = sum(rejected(res[j.id]) == should_reject(labels[j.id], prof) for j in jobs) / len(jobs)
    core = [j for j in jobs if grade(j) == 2]
    shown = sum(not rejected(res[j.id]) and res[j.id].score >= review for j in core)
    return {"ndcg10": ndcg, "p10": p10, "r20": r20, "false_exclusion": len(excluded) / max(1, len(fitting)),
            "hidden": len(hidden) / max(1, len(fitting)), "eligibility_acc": agree,
            "core_coverage": shown / max(1, len(core)), "n_core": len(core), "drift": drift, "ms": ms,
            "llm_band": sum(not rejected(r) and 55 <= r.score <= 100 for r in res.values())}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--semantic", action="store_true", help="use the local embedding model (both matchers)")
    ap.add_argument("--split", default="all", choices=["all", "dev", "heldout"])
    ap.add_argument("--json", default="")
    args = ap.parse_args()
    import _old_matcher

    old_mod = _old_matcher.load()
    jobs, labels = load_postings(args.split)
    print(f"{len(jobs)} postings ({args.split}); embedder: {'semantic' if args.semantic else 'hashing'}; no AI calls\n")
    tmp = Path(tempfile.mkdtemp())
    out: dict[str, dict] = {}
    for path in sorted((ROOT / "profiles" / "benchmark").glob("*.yaml")):
        name = path.stem
        major = PROFILE_MAJOR.get(name, name)
        prof = CandidateProfile.load(path)
        row = {}
        for which in ("old", "new"):
            s = Settings(data_dir=str(tmp / f"{name}-{which}"))
            s.llm.provider = "none"
            s.matching.use_llm = False
            s.matching.embedder = "semantic" if args.semantic else "hashing"
            if which == "old":
                s.targets.interests = list(_old_matcher.OLD_INTERESTS)   # the old default, applied to everyone
            db = Database(s.db_path)
            pa = ProfileAgent(prof, db)
            agent = (old_mod.MatchingAgent if which == "old" else MatchingAgent)(s, db, pa, None)
            row[which] = evaluate(agent, jobs, labels, major, prof, s.matching.review_threshold)
        out[name] = row
    keys = [("ndcg10", "NDCG@10"), ("p10", "P@10"), ("r20", "R@20"), ("core_coverage", "core shown"),
            ("false_exclusion", "false excl"), ("eligibility_acc", "elig acc")]
    print(f"{'profile':36}" + "".join(f"{lab:>20}" for _, lab in keys))
    print(f"{'':36}" + "".join(f"{'old -> new':>20}" for _ in keys))
    for name, row in out.items():
        cells = "".join(f"{row['old'][k]:>9.2f} -> {row['new'][k]:<6.2f}" for k, _ in keys)
        print(f"{name + ' (' + str(row['new']['n_core']) + ' core)':36}{cells}")
    for which in ("old", "new"):
        avg = {k: sum(r[which][k] for r in out.values() if not math.isnan(r[which][k])) / len(out) for k, _ in keys}
        print(f"{'MEAN ' + which:36}" + "".join(f"{avg[k]:>20.3f}" for k, _ in keys))
    ms = sum(r["new"]["ms"] for r in out.values()) / len(out)
    drift = max(r["new"]["drift"] for r in out.values())
    band = sum(r["new"]["llm_band"] for r in out.values()) / len(out)
    print(f"\nnew: {ms:.1f} ms/posting, max score drift on repeat {drift:.3f}, {band:.0f} postings/profile in the "
          "optional AI-review band (0 AI calls made; tokens 0; cost $0)")
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

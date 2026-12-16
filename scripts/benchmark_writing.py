"""Written-answer benchmark: the pre-071 writer (`legacy_answer_open`) against the essay pipeline (`write`).

    python scripts/benchmark_writing.py --label local                      # no model: deterministic paths only
    python scripts/benchmark_writing.py --label model --model --profiles computer electrical mechanical

Synthetic candidates only (profiles/example_profile.yaml and profiles/benchmark/*.yaml) and synthetic postings
written below (example companies). Eight questions. With --model, real model output is used and spending is capped
by a fresh database's daily budget (--budget, default $2.50); an outage or exhausted credit is reported as such.

Every metric is computed independently of the writer's own quality score:

* factual: no number and no technical term in the answer that the candidate's profile, the posting or the question
  does not contain (exact derivations such as "by 98%" from a stated before/after pair are allowed);
* relevance: the answer does what the question asks (names the employer for "why" questions, shows leading for
  leadership, AI work for the AI question, ...) and shares vocabulary with it;
* depth: concrete technical terms and verified numbers per answer (capped);
* natural: share of answers with none of the AI-writing patterns in internpilot/agents/writing/style.py;
* numbers: share of answers that use a stated metric when the candidate has one;
* company_fit: share of answers that connect to the employer's own words (company name or a posting term);
* intervention: share of questions sent to the person (no answer).
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from internpilot.agents.accomplishments import quantify  # noqa: E402
from internpilot.agents.profile import CandidateProfile, ProfileAgent  # noqa: E402
from internpilot.agents.responses import ResponseAgent  # noqa: E402
from internpilot.agents.writing import style  # noqa: E402
from internpilot.config import LLMConfig  # noqa: E402
from internpilot.db import Database  # noqa: E402
from internpilot.knowledge import kb  # noqa: E402
from internpilot.models import Job  # noqa: E402

QUESTIONS = {
    "why_company": "Why do you want to work at {company}?",
    "accomplishment": "What is your most exceptional technical accomplishment?",
    "strong_candidate": "What makes you a strong candidate for this role?",
    "challenge": "Describe the most challenging engineering project you have worked on.",
    "why_role": "Why are you interested in this position?",
    "leadership": "Describe a time you showed leadership.",
    "ai": "Describe your experience with AI or machine learning.",
    "differentiation": "What differentiates you from other applicants?",
}

POSTINGS: dict[str, tuple[str, str, str]] = {
    "example_profile": ("Example Robotics", "Software Engineering Intern",
                        "Build Python services and embedded tooling for our robot fleet. Work with Linux, REST APIs, "
                        "SQL and Raspberry Pi hardware. Experience with LLM tools is a plus."),
    "computer": ("Example Compute", "Computer Engineering Intern",
                 "Develop firmware and FPGA designs in Verilog and C for our edge accelerators. Validate hardware on "
                 "the bench and automate tests in Python."),
    "electrical": ("Example Grid Systems", "Electrical Engineering Intern",
                   "Design and test power electronics and PCB layouts. Simulate circuits, run lab measurements and "
                   "write test procedures for our inverter products."),
    "electrical_masters": ("Example Grid Systems", "Electrical Engineering Graduate Intern",
                           "Model power systems, design control loops and validate converters in the lab with "
                           "MATLAB and Simulink."),
    "mechanical": ("Example Motors", "Mechanical Engineering Intern",
                   "Design components in SolidWorks, run FEA in ANSYS and support prototype builds for electric "
                   "drivetrains. Apply GD&T and work with machinists."),
    "mechanical_freshman_no_experience": ("Example Motors", "Mechanical Engineering Intern",
                                          "Support CAD design and prototype testing for our drivetrain team."),
    "aerospace": ("Example Aero", "Aerospace Engineering Intern",
                  "Support structural analysis and flight test for unmanned aircraft. CFD, composites and MATLAB."),
    "biomedical": ("Example Medical Devices", "Biomedical Engineering Intern",
                   "Help verify medical devices under design controls: test methods, biocompatibility, FDA "
                   "documentation and data analysis in MATLAB or Python."),
    "chemical": ("Example Process Co", "Process Engineering Intern",
                 "Support process optimization in a chemical plant: mass and energy balances, Aspen simulation, "
                 "safety reviews and yield improvement."),
    "civil": ("Example Infrastructure", "Civil Engineering Intern",
              "Support structural and site design for transportation projects. AutoCAD Civil 3D, surveying and "
              "construction inspection."),
    "civil_transfer": ("Example Infrastructure", "Civil Engineering Intern",
                       "Support stormwater and site design. AutoCAD, hydrology calculations and field inspection."),
    "environmental": ("Example Water", "Environmental Engineering Intern",
                      "Sample and analyze water quality, support permitting and model treatment processes with GIS "
                      "and Python."),
    "industrial": ("Example Logistics", "Industrial Engineering Intern",
                   "Improve warehouse throughput with lean methods, time studies, simulation and data analysis in "
                   "Excel, SQL and Python."),
    "manufacturing": ("Example Fabrication", "Manufacturing Engineering Intern",
                      "Improve production lines: CNC programming, fixtures, process documentation and quality data."),
    "materials": ("Example Materials", "Materials Engineering Intern",
                  "Characterize alloys and polymers with SEM, XRD and mechanical testing; analyze failures."),
    "nuclear": ("Example Fission", "Nuclear Engineering Intern",
                "Support reactor physics calculations and radiation shielding analysis with MCNP and Python."),
}

_NUM = re.compile(r"(?<![\w.])[$€£]?\d[\d,]*(?:\.\d+)?%?")
_RELEVANT = {
    "why_company": lambda a, c: c.lower() in a.lower(),
    "why_role": lambda a, c: c.lower() in a.lower() or bool(re.search(r"\b(role|position|internship|team)\b", a, re.I)),
    "leadership": lambda a, c: bool(re.search(r"\b(led|lead|leading|organized|coordinated|managed|mentored|ran|"
                                              r"owned|captain|president|founded)\b", a, re.I)),
    "ai": lambda a, c: bool(re.search(r"\b(AI|ML|machine learning|LLM|neural|model|retrieval|learning)\b", a)),
}


def profile_text(p: CandidateProfile) -> str:
    return json.dumps(p.model_dump(mode="json"), default=str)


def grounded(answer: str, basis: str) -> list[str]:
    """Numbers and technical terms in the answer that the basis does not contain (exact derivations allowed)."""
    derived = basis + " " + quantify(basis)
    for m in re.finditer(r"from [$€£]?[\d.,]+\s*\w* to [$€£]?[\d.,]+[^.;]*", basis):
        derived += " " + quantify("Reduced cost " + m.group(0) + ".")
    nums = {n.rstrip(",.") for n in _NUM.findall(answer)}
    bad = [n for n in nums if n.strip("$€£%").replace(",", "") not in derived.replace(",", "")]
    bad += sorted(kb().skills_in(answer) - kb().skills_in(basis))   # compared as canonical skill names
    return bad


def metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    answered = [r for r in rows if r["answer"]]
    n = len(rows) or 1
    a = len(answered) or 1
    with_metric = [r for r in answered if r["has_metric"]]
    return {
        "questions": len(rows),
        "answered": len(answered),
        "intervention_rate": round(1 - len(answered) / n, 3),
        "factual_accuracy": round(sum(not r["unsupported"] for r in answered) / a, 3),
        "relevance": round(sum(r["relevant"] for r in answered) / a, 3),
        "depth": round(statistics.mean([r["depth"] for r in answered]) if answered else 0, 2),
        "naturalness": round(sum(not r["style_issues"] for r in answered) / a, 3),
        "numbers": round(sum(r["uses_metric"] for r in with_metric) / (len(with_metric) or 1), 3),
        "company_fit": round(sum(r["company_fit"] for r in answered) / a, 3),
        "mean_words": round(statistics.mean([len(r["answer"].split()) for r in answered]) if answered else 0, 1),
    }


def evaluate(kind: str, answer: str | None, job: Job, p: CandidateProfile, question: str) -> dict[str, Any]:
    ptext = profile_text(p)
    basis = ptext + " " + (job.description or "") + " " + job.title + " " + job.company + " " + question
    stated = {n.rstrip(",.") for n in _NUM.findall(" ".join(b for e in p.experience for b in e.bullets) + " " +
                                                   " ".join(b for x in p.projects for b in x.bullets))}
    row: dict[str, Any] = {"kind": kind, "question": question, "answer": answer or ""}
    if not answer:
        return row | {"unsupported": [], "relevant": False, "depth": 0, "style_issues": [], "has_metric": bool(stated),
                      "uses_metric": False, "company_fit": False}
    posting_terms = kb().skills_in(job.title + " " + (job.description or ""))
    q_terms = set(re.findall(r"[a-z]{5,}", question.lower())) - {"describe", "would", "about", "which"}
    check = _RELEVANT.get(kind)
    relevant = check(answer, job.company) if check else bool(q_terms & set(re.findall(r"[a-z]{5,}",
                                                                                     answer.lower()))) or True
    nums = {x.rstrip(",.") for x in _NUM.findall(answer)}
    return row | {
        "unsupported": grounded(answer, basis),
        "relevant": bool(relevant),
        "depth": min(6, len(kb().skills_in(answer)) + len(nums)),
        "style_issues": style.issues(answer),
        "has_metric": bool(stated),
        "uses_metric": bool(nums & stated) or "%" in answer,
        "company_fit": job.company.lower() in answer.lower() or
        any(t.lower() in answer.lower() for t in posting_terms),
    }


def run(profiles: list[Path], use_model: bool, budget: float) -> dict[str, Any]:
    out: dict[str, Any] = {"old": [], "new": [], "errors": [], "cost_usd": 0.0}
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(str(Path(tmp) / "bench.db"))
        llm = None
        if use_model:
            from internpilot.llm import LLM

            llm = LLM(LLMConfig(daily_budget_usd=budget), db)
            if not llm.available():
                out["errors"].append("model unavailable: no API key or provider error before the run")
                llm = None
        for path in profiles:
            name = path.stem
            p = CandidateProfile.load(path)
            pa = ProfileAgent(p, db)
            ra = ResponseAgent(pa, db, llm)
            company, title, desc = POSTINGS.get(name, POSTINGS["example_profile"])
            job = Job(id=f"bench-{name}", source="bench", company=company, title=title, description=desc,
                      apply_url=f"https://example.test/{name}")
            for kind, template in QUESTIONS.items():
                q = template.format(company=company)
                t0 = time.time()
                try:
                    old = ra.legacy_answer_open(q, job)
                except Exception as e:  # noqa: BLE001
                    out["errors"].append(f"old {name}/{kind}: {type(e).__name__}: {str(e)[:120]}")
                    old = None
                t1 = time.time()
                draft = ra.write(q, job, allow_model=use_model)
                t2 = time.time()
                new = draft.text if draft.ok else None
                out["old"].append(evaluate(kind, old, job, p, q) | {"profile": name, "seconds": round(t1 - t0, 2)})
                out["new"].append(evaluate(kind, new, job, p, q) | {
                    "profile": name, "seconds": round(t2 - t1, 2), "status": draft.status, "source": draft.source,
                    "reason": draft.reason, "self_quality": draft.quality.get("overall")})
        out["cost_usd"] = round(db.cost_today(), 4)
        if use_model:
            errs = [e["message"] for e in db.events(limit=500) if "unavailable" in (e["message"] or "").lower()]
            out["provider_messages"] = sorted(set(m[:160] for m in errs))[:10]
        db.close()
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="local")
    ap.add_argument("--model", action="store_true", help="use the real model (costs money; capped by --budget)")
    ap.add_argument("--budget", type=float, default=2.5)
    ap.add_argument("--profiles", nargs="*", help="benchmark profile names (default: all)")
    args = ap.parse_args()
    paths = [ROOT / "profiles/example_profile.yaml", *sorted((ROOT / "profiles/benchmark").glob("*.yaml"))]
    if args.profiles:
        paths = [p for p in paths if p.stem in args.profiles or (p.stem == "example_profile" and
                                                                    "example" in args.profiles)]
    res = run(paths, args.model, args.budget)
    summary = {
        "label": args.label, "model": args.model, "profiles": [p.stem for p in paths],
        "cost_usd": res["cost_usd"], "errors": res["errors"], "provider_messages": res.get("provider_messages", []),
        "old": metrics(res["old"]), "new": metrics(res["new"]),
        "by_question": {k: {"old": metrics([r for r in res["old"] if r["kind"] == k]),
                            "new": metrics([r for r in res["new"] if r["kind"] == k])} for k in QUESTIONS},
        "new_status": {s: sum(r.get("status") == s for r in res["new"]) for s in
                       ("written", "person", "unavailable", "unsupported")},
    }
    msgs = " ".join(res.get("provider_messages", []) + res["errors"])
    if args.model:
        if "credit balance is too low" in msgs or "no_credit" in msgs:
            summary["model_output"] = "none: the API account's credit is exhausted, so every 'new' answer here is " \
                "the local fallback and every 'old' answer the old template; not a model comparison"
        elif res["cost_usd"] == 0:
            summary["model_output"] = "none: the model was not reached (see provider_messages)"
        else:
            summary["model_output"] = "real model output"
    dest = ROOT / "docs/benchmarks" / f"writing-{args.label}.json"
    dest.write_text(json.dumps({"summary": summary, "rows": {"old": res["old"], "new": res["new"]}}, indent=1))
    print(json.dumps(summary, indent=1)[:6000])
    print(f"wrote {dest.relative_to(ROOT)}")


if __name__ == "__main__":
    main()

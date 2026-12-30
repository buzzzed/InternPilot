"""BAML against the Pydantic path for structured answers (decision 087). Offline: no model, no network, no key.

    python scripts/benchmark_baml.py            # writes docs/benchmarks/baml.json

1. Reading. Correct answers for synthetic candidates are damaged in known ways and read back three ways: Pydantic (what
   the app does today), BAML's parser on its own, and `repair` (Pydantic, then BAML behind the same-words check).
   Correct = the original answer; missed = nothing returned; wrong = something else returned as if it were the answer.
   Then random damage nobody designed for: one to three structural characters deleted, doubled or swapped.
2. Whole pipeline. The real QuestionResolver, EssayWriter, router, budgets and usage rows run against a simulated model
   that always knows the right answer and damages a set share of its replies. Every loss is therefore the system's.
3. Size of the type description in the prompt against the JSON schema.

Measured here: outcomes, calls, escalations, parse time. Estimated: tokens (the project's characters / 2.5 rule), cost
(those tokens at registry prices), model latency (the mean of 14 resolve calls in the owner's usage table, 2.7 s).
Assumed: how often and how a model damages a reply. Nothing here says how well a real model writes or how it responds
to the shorter type description; that needs a paid run.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import sys
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from benchmark_writing import POSTINGS, QUESTIONS, grounded, profile_text  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from internpilot.agents.profile import CandidateProfile, ProfileAgent  # noqa: E402
from internpilot.agents.resolver import Question, QuestionResolver, Resolved  # noqa: E402
from internpilot.agents.responses import ResponseAgent  # noqa: E402
from internpilot.agents.writing import company  # noqa: E402
from internpilot.agents.writing.company import BriefOut  # noqa: E402
from internpilot.agents.writing.pipeline import EssayOut  # noqa: E402
from internpilot.config import BudgetConfig, LLMConfig  # noqa: E402
from internpilot.db import Database  # noqa: E402
from internpilot.inference import baml_contracts as bc  # noqa: E402
from internpilot.inference.providers import MockProvider, _parse, estimate_tokens  # noqa: E402
from internpilot.inference.types import Result, Usage  # noqa: E402
from internpilot.llm import CURRENT_JOB, LLM  # noqa: E402
from internpilot.models import Job  # noqa: E402

CALL_SECONDS = 2.72      # mean of 14 real resolve calls (2,876 ms x 9, 2,439 ms x 5), docs/benchmarks/baml.md
KEYS = r"decision|answer|selections|fact_ids|why|sentences|text|evidence|priorities|mission"


# ------------------------------------------------------------------ damage
def _pretty(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False)


def _single(d: dict) -> str:
    return repr(d)


def _raw_newline(d: dict) -> str:
    """A real line break inside the longest string (JSON needs \\n)."""
    longest = max((v for v in re.findall(r'"((?:[^"\\]|\\.)*)"', _pretty(d))), key=len)
    return _pretty(d).replace(longest, longest.replace(" ", "\n", 1), 1)


def _quoted(d: dict) -> dict:
    """The same answer with the first word of its longest string in quotation marks."""
    longest = max((v for v in re.findall(r'"((?:[^"\\]|\\.)*)"', _pretty(d))), key=len)
    first = longest.split(" ")[0]
    return json.loads(_pretty(d).replace(longest, longest.replace(first, f'\\"{first}\\"', 1), 1))


def _inner_quotes(d: dict) -> str:
    return _pretty(_quoted(d)).replace('\\"', '"')


def _scalar_list(d: dict) -> str:
    return re.sub(r'\[("(?:[^"\\]|\\.)*")\]', r"\1", _pretty(d))


def _other(d: dict) -> dict:
    o = json.loads(json.dumps(d))
    if "sentences" in o:
        o["sentences"] = [{"text": "I led the whole team alone.", "evidence": ["E1"]}]
    elif "answer" in o:
        o["answer"] = "No" if o["answer"] == "Yes" else "Something else"
    else:
        o["priorities"] = ["something else entirely"]
    return o


def _cut(share: float) -> Callable[[dict], str]:
    def f(d: dict) -> str:
        s = _pretty(d)
        return s[:max(20, int(len(s) * share))]
    return f


def _lost_text(d: dict) -> str:
    """An essay with one more sentence whose text is missing: there is no right reading of it."""
    if "sentences" not in d:
        return _pretty(d)      # does not apply
    return _single({**d, "sentences": [*d["sentences"], {"evidence": ["E9"]}]})


# name: (damage, recoverable). Recoverable = one right reading exists.
DAMAGE: dict[str, tuple[Callable[[dict], str], bool]] = {
    "none": (_pretty, True),
    "markdown fence": (lambda d: f"```json\n{json.dumps(d, indent=2, ensure_ascii=False)}\n```", True),
    "text around it": (lambda d: f"Here is the answer:\n{_pretty(d)}\nLet me know!", True),
    "enum capitalized": (lambda d: _pretty(d).replace('"decision": "a', '"decision": "A'), True),
    "trailing commas": (lambda d: re.sub(r"([\]}])", r",\1", _pretty(d)).replace("[,]", "[]"), True),
    "single quotes": (_single, True),
    "bare keys": (lambda d: re.sub(rf'"({KEYS})":', r"\1:", _pretty(d)), True),
    "unescaped quotes": (_inner_quotes, True),
    "raw line break": (_raw_newline, True),
    "string for a list": (_scalar_list, True),
    "null for a list": (lambda d: _pretty(d).replace("[]", "null"), True),
    "missing commas": (lambda d: _pretty(d).replace('", "', '" "').replace('], "', '] "'), True),
    "cut off at 50%": (_cut(0.5), False),
    "cut off at 80%": (_cut(0.8), False),
    "cut off at 95%": (_cut(0.95), False),
    "two answers": (lambda d: f"{_single(d)}\nActually:\n{_single(_other(d))}", False),
    "damaged item": (_lost_text, False),
    "prose only": (lambda d: "I can't answer this from the facts; needs_human or needs_person.", False),
    "empty": (lambda d: "", False),
}


# ------------------------------------------------------------------ synthetic candidates and right answers
def candidates(db: Database) -> list[tuple[str, CandidateProfile, ProfileAgent, Job]]:
    out = []
    for path in [ROOT / "profiles/example_profile.yaml", *sorted((ROOT / "profiles/benchmark").glob("*.yaml"))]:
        p = CandidateProfile.load(path)
        name, title, desc = POSTINGS.get(path.stem, POSTINGS["example_profile"])
        out.append((path.stem, p, ProfileAgent(p, db), Job(
            id=f"bench-{path.stem}", source="bench", company=name, title=title, description=desc,
            apply_url=f"https://example.test/{path.stem}")))
    return out


FIELDS = [   # questions the rules leave to the model: (label, kind, options, which facts settle it, right answer)
    ("Which of these best describes your field?", "select", ["Engineering", "Business", "Arts"], r"major|degree|b\.?s", "Engineering"),
    ("In which setting have you done technical work?", "select", ["Project or job", "None"], r"project|intern|experience", "Project or job"),
    ("Name one technical skill you use most", "text", [], r"skill", None),
    ("Name the school that will issue your degree", "text", [], r"school|universit|college", None),
]


def field_answers(pa: ProfileAgent) -> list[tuple[Question, dict]]:
    out = []
    for label, kind, options, rx, fixed in FIELDS:
        fact = next((f for f in pa.facts.facts if re.search(rx, f.text, re.I) and not getattr(f, "sensitive", False)),
                    None)
        if fact is None:
            continue
        value = fixed or " ".join(re.sub(r"^[^:]*:\s*", "", fact.text).split(",")[0].split()[:6]).strip(" .;")
        q = Question(label=label, kind=kind, options=options, required=True)
        out.append((q, {"decision": "answer", "answer": value, "selections": [], "fact_ids": [fact.id],
                        "why": "Stated in the profile"}))
    return out


def essay_answer(ra: ResponseAgent, question: str, job: Job) -> dict | None:
    """An essay known to pass every check: the sentences and evidence ids of the pipeline's own local draft. None when
    the candidate's documents hold nothing that answers the question."""
    kept: list = []
    finish = ra.writer._finish

    def watch(claims, *a, **kw):  # noqa: ANN001, ANN202
        d = finish(claims, *a, **kw)
        if d.ok:
            kept[:] = claims
        return d

    ra.writer._finish = watch  # type: ignore[method-assign]
    try:
        draft = ra.write(question, job, allow_model=False, preview=True)
    finally:
        ra.writer._finish = finish  # type: ignore[method-assign]
    if not draft.ok:
        return None
    return {"decision": "answer", "sentences": [{"text": c.text, "evidence": c.evidence} for c in kept], "why": ""}


# ------------------------------------------------------------------ 1. reading
def unguarded(schema: type[BaseModel], text: str) -> BaseModel | None:
    """BAML's parser on its own, then Pydantic: what a straightforward integration would accept."""
    loaded = bc._load()
    assert loaded
    rt, classes = loaded
    try:
        r = rt.parse_llm_response(bc.CONTRACTS[schema.__name__], text, classes, classes, classes, False,
                                  rt.create_context_manager(), None, None, {})
        return schema.model_validate(bc._without_nulls(r.model_dump()))
    except Exception:  # noqa: BLE001
        return None


READERS: dict[str, Callable[[type[BaseModel], str], BaseModel | None]] = {
    "pydantic": _parse,
    "baml alone": unguarded,
    "repair": lambda s, t: _parse(s, t) or bc.repair(s, t),
}


def same(a: BaseModel | None, gold: BaseModel) -> bool:
    """Equal up to how white space inside a string is written."""
    def flat(m: BaseModel) -> str:
        return re.sub(r"\s+", " ", re.sub(r"\\n", " ", m.model_dump_json()))
    return a is not None and flat(a) == flat(gold)


def reading(golds: list[tuple[type[BaseModel], dict]]) -> dict[str, Any]:
    table: dict[str, dict[str, dict[str, int]]] = {}
    times: dict[str, list[float]] = defaultdict(list)
    for name, (damage, recoverable) in DAMAGE.items():
        row: dict[str, dict[str, int]] = {r: {"correct": 0, "missed": 0, "wrong": 0} for r in READERS}
        n = 0
        for schema, d in golds:
            text = damage(d)
            gold = schema.model_validate(_quoted(d) if damage is _inner_quotes else d)
            if name != "none" and text == _pretty(d):
                continue      # this damage does not apply to this answer (no empty list to null, ...)
            n += 1
            for reader, read in READERS.items():
                t0 = time.perf_counter()
                got = read(schema, text)
                times[reader].append((time.perf_counter() - t0) * 1000)
                if got is None:
                    key = "missed" if recoverable else "correct"     # refusing an unreadable answer is right
                else:
                    key = "correct" if recoverable and same(got, gold) else "wrong"
                row[reader][key] += 1
        table[name] = {"cases": {"n": n, "recoverable": int(recoverable)}, **row}
    totals: dict[str, Any] = {}
    for reader in READERS:
        rec = [t for t in table.values() if t["cases"]["recoverable"]]
        bad = [t for t in table.values() if not t["cases"]["recoverable"]]
        n_rec, n_bad = (sum(t["cases"]["n"] for t in g) for g in (rec, bad))
        totals[reader] = {
            "recoverable_cases": n_rec, "read_correctly": sum(t[reader]["correct"] for t in rec),
            "missed": sum(t[reader]["missed"] for t in rec),
            "read_wrongly": sum(t[reader]["wrong"] for t in rec), "unreadable_cases": n_bad,
            "wrongly_accepted": sum(t[reader]["wrong"] for t in bad),
            "median_ms": round(statistics.median(times[reader]), 3),
            "p95_ms": round(statistics.quantiles(times[reader], n=20)[-1], 3)}
    return {"by_damage": table, "totals": totals}


def _words(m: BaseModel) -> list:
    """Every value's words and every list's length. Punctuation is ignored, because the damage may hit the text's own."""
    out: list = []

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            out.append(sum(1 for x in v if x))
            for x in v:
                walk(x)
        else:
            out.append(re.findall(r"\w+", str(v)))
    walk(m.model_dump())
    return out


def random_damage(golds: list[tuple[type[BaseModel], dict]], edits: int, seed: int = 7) -> dict[str, Any]:
    """Only answers Pydantic cannot read count: those are the ones a second reader would be given."""
    rng = random.Random(seed)
    out: dict[str, Any] = {"answers": edits, "unreadable_by_pydantic": 0}
    out |= {k: {"right": 0, "none": 0, "wrong": 0} for k in ("baml alone", "repair")}
    wrong: dict[str, int] = defaultdict(int)
    for _ in range(edits):
        schema, d = rng.choice(golds)
        t = _single(d) if rng.random() < 0.3 else _pretty(d)
        for _ in range(rng.choice([1, 1, 2, 3])):
            at = rng.choice([k for k, ch in enumerate(t) if ch in "{}[]\",:'" and not (
                ch == "'" and t[k - 1:k].isalnum() and t[k + 1:k + 2].isalnum())])
            new = rng.choice(["", t[at] * 2, rng.choice('{}[]",: ')])
            t = t[:at] + new + t[at + 1:]
        if _parse(schema, t) is not None:
            continue
        out["unreadable_by_pydantic"] += 1
        gold = _words(schema.model_validate(d))
        for name, got in (("baml alone", unguarded(schema, t)), ("repair", bc.repair(schema, t))):
            verdict = "none" if got is None else "right" if _words(got) == gold else "wrong"
            out[name][verdict] += 1
            if name == "repair" and verdict == "wrong":
                wrong[schema.__name__] += 1
    out["repair_wrong_by_type"] = dict(wrong)
    return out


# ------------------------------------------------------------------ 2. whole pipeline
class Simulated(MockProvider):
    """Knows every right answer; damages a share of its replies the way DAMAGE says. The same reply numbers are
    damaged the same way in every mode, so modes differ only in how the app reads them."""

    def __init__(self, rate: float, kinds: list[str], seed: int):
        super().__init__()
        self.rate, self.kinds, self.seed = rate, kinds, seed
        self.answer: dict = {}      # the right answer to the question being asked now
        self.damaged = 0

    def complete(self, spec, req):  # noqa: ANN001
        prompt = str(req.prompt)
        d = {"priorities": [], "mission": ""} if req.purpose == "employer_brief" else self.answer
        asked = prompt.split("\n\nAnswer in JSON")[0]
        rng = random.Random(f"{self.seed}|{spec.id}|{asked}")
        text, stop = _pretty(d), "end_turn"
        if rng.random() < self.rate:
            self.damaged += 1
            kind = rng.choice(self.kinds)
            text = DAMAGE[kind][0](d)
            stop = "max_tokens" if kind.startswith("cut off") else stop
        schema = estimate_tokens(json.dumps(req.schema.model_json_schema())) if req.native else 0
        usage = Usage(input_tokens=estimate_tokens(req.system + prompt) + schema, output_tokens=estimate_tokens(text))
        parsed = _parse(req.schema, text) if stop == "end_turn" else None
        return Result(text=text, usage=usage, model=spec.id, stop_reason=stop, parsed=parsed, provider="mock")


def pipeline(mode: str, rate: float, kinds: list[str], seeds: int) -> dict[str, Any]:
    c: dict[str, float] = defaultdict(float)
    with tempfile.TemporaryDirectory() as shared:
        people = candidates(Database(str(Path(shared) / "facts.db")))
        for seed in range(seeds):
            for name, p, _pa, job in people:     # one database per person, as in the app
                with tempfile.TemporaryDirectory() as tmp:
                    db = Database(str(Path(tmp) / f"{name}.db"))
                    _one_application(c, db, p, job, mode, rate, kinds, seed)
                    db.close()
    apps = seeds * len(people)
    out: dict[str, Any] = {k: int(v) for k, v in c.items() if k != "cost_usd"}
    out |= {"applications": apps, "cost_usd": round(c["cost_usd"], 5),
            "usd_per_1000_applications": round(1000 * c["cost_usd"] / apps, 3),
            "model_seconds_per_application": round(CALL_SECONDS * c["calls"] / apps, 1)}
    return out


def _one_application(c: dict[str, float], db: Database, p: CandidateProfile, job: Job, mode: str, rate: float,
                     kinds: list[str], seed: int) -> None:
    company._TRIED.clear()
    cfg = LLMConfig(provider="mock", retry_base_seconds=0, daily_budget_usd=100, budgets=BudgetConfig(
        per_application_usd=1, per_application_calls=1000, per_application_frontier=1000, frontier_per_day=1000,
        monthly_usd=1000), min_pass_rate=0.0)
    cfg.baml = mode  # type: ignore[assignment]
    llm = LLM(cfg, db)
    sim = Simulated(rate, kinds, seed)
    llm.providers["mock"] = sim
    pa = ProfileAgent(p, db)
    ra = ResponseAgent(pa, db, llm)
    rs = QuestionResolver(pa, ra, db, llm)
    token = CURRENT_JOB.set(job.id)
    try:
        for q, d in field_answers(pa):
            sim.answer = d
            ans, _why = rs.reason(q, job)
            c["fields"] += 1
            c["fields_right"] += ans is not None and ans.value == d["answer"]
            c["fields_wrong"] += ans is not None and ans.value != d["answer"]
        basis = profile_text(p) + " ".join([job.company, job.title, job.description or ""])
        for template in QUESTIONS.values():
            question = template.format(company=job.company)
            right = essay_answer(ra, question, job)
            if right is None:
                continue
            sim.answer = right
            draft = ra.write(question, job)
            ids = {i for x in right["sentences"] for i in x["evidence"]}
            c["essays"] += 1
            by_model = draft.ok and draft.source not in ("local", "saved")
            c["essays_by_model"] += by_model
            c["essays_local"] += draft.ok and not by_model
            c["essays_none"] += not draft.ok
            c["accomplishments_kept"] += by_model and len(draft.evidence) >= len(ids)
            c["essays_unsupported"] += bool(draft.ok and grounded(draft.text or "", basis + question))
    finally:
        CURRENT_JOB.reset(token)
    rows = db._all("SELECT purpose, status, escalated, input_tokens, output_tokens, cost_usd FROM llm_usage "
                   "WHERE COALESCE(cached, 0) = 0")
    c["calls"] += len(rows)
    c["damaged"] += sim.damaged
    for r in rows:
        c["unparsed"] += r["status"] == "unparsed"
        c["rejected"] += r["status"] == "invalid"
        c["escalated"] += bool(r["escalated"])
        c["input_tokens"] += r["input_tokens"]
        c["output_tokens"] += r["output_tokens"]
        c["cost_usd"] += r["cost_usd"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--edits", type=int, default=120_000, help="randomly damaged answers to read")
    ap.add_argument("--out", default=str(ROOT / "docs/benchmarks/baml.json"))
    args = ap.parse_args()
    if bc.format_text(Resolved) is None:
        sys.exit("baml-py is not installed: pip install baml-py==0.226.3")
    golds: list[tuple[type[BaseModel], dict]] = []
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(str(Path(tmp) / "gold.db"))
        for _name, _p, pa, job in candidates(db):
            golds += [(Resolved, d) for _q, d in field_answers(pa)]
            facts = [f.text for f in pa.facts.facts if len(f.text) > 40][:3]
            golds.append((EssayOut, {"decision": "answer", "sentences": [
                {"text": t, "evidence": [f"E{i + 1}"]} for i, t in enumerate(facts)], "why": ""}))
            words = re.findall(r"[A-Za-z][\w&-]+(?: [a-z][\w&-]+){1,3}", job.description or "")[:4]
            golds.append((BriefOut, {"priorities": words, "mission": words[0]}))
        db.close()
    res: dict[str, Any] = {"answers": len(golds), "reading": reading(golds),
                           "random_damage": random_damage(golds, args.edits)}
    every = [k for k in DAMAGE if k != "none"]
    # What a finished, schema-constrained Claude 5.5 answer can still get wrong, and what ends one early.
    constrained = ["enum capitalized", "cut off at 50%", "cut off at 80%", "cut off at 95%"]
    res["pipeline"] = [
        {"profile": profile, "damage_rate": rate, "mode": mode, **pipeline(mode, rate, kinds, args.seeds)}
        for profile, kinds, rates in (("schema not enforced", every, (0.0, 0.05, 0.2)),
                                      ("schema enforced (Claude)", constrained, (0.05,)))
        for rate in rates for mode in ("off", "repair", "prompt")]
    res["type_tokens"] = {s.__name__: {
        "json_schema": estimate_tokens(json.dumps(s.model_json_schema())),
        "baml": estimate_tokens(bc.format_text(s) or "")} for s in (Resolved, EssayOut, BriefOut)}
    Path(args.out).write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps({"answers": res["answers"], "totals": res["reading"]["totals"],
                      "random_damage": res["random_damage"], "type_tokens": res["type_tokens"]}, indent=1))
    for k, t in res["reading"]["by_damage"].items():
        print(f"{k:20s} n={t['cases']['n']:3d} " + "  ".join(
            f"{r}: {t[r]['correct']}/{t[r]['missed']}/{t[r]['wrong']}" for r in READERS))
    for r in res["pipeline"]:
        print(r)


if __name__ == "__main__":
    main()

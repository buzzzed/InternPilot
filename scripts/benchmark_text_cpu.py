"""CPU benchmark for the text hot paths: dedupe keys, tokenizing and phrase (skill and field) matching.

    python scripts/benchmark_text_cpu.py [--n 100] [--repeat 5] [--baseline <older checkout>] [--json out.json]

Measures the Python and Rust phrase scanners (and, with --baseline, the code before them) on the same seeded synthetic
postings: time per call, a full rule-only `MatchingAgent.score`, memory and first-call cost. No network, no model.
"""
from __future__ import annotations

import argparse
import cProfile
import hashlib
import importlib.util
import json
import os
import pstats
import random
import resource
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(os.environ.get("BENCH_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT))

from internpilot.agents.matching import MatchingAgent  # noqa: E402
from internpilot.agents.profile import CandidateProfile, ProfileAgent  # noqa: E402
from internpilot.config import Settings  # noqa: E402
from internpilot.db import Database  # noqa: E402
from internpilot.embeddings import _tokens  # noqa: E402
from internpilot.knowledge import kb  # noqa: E402
from internpilot.models import Job, make_dedupe_key  # noqa: E402

FILLER = """We are looking for a motivated student to join the platform group this summer. You will design, build and
test real systems with a mentor, present your results, and write clear documentation. The team ships every two weeks
and values careful reviews. Benefits include housing support, relocation and a learning budget. Applicants must be
enrolled in a degree program and able to work on site. We are an equal opportunity employer and consider everyone.
""".split()
ROLES = ["Software Engineering", "Embedded Systems", "Mechanical Design", "Data Science", "Civil Site", "Controls",
         "Process", "Manufacturing", "Hardware Verification", "Machine Learning"]
CITIES = ["Austin, TX", "Seattle, WA", "Remote - US", "New York, NY", "São Paulo, Brazil", "Zürich, Switzerland"]


def postings(n: int, seed: int = 7, words: int = 550) -> list[Job]:
    """`n` synthetic postings of about 4,000 characters, each naming 6 to 20 phrases from the vocabulary."""
    rng = random.Random(seed)
    vocab = sorted(kb().canon)
    out = []
    for i in range(n):
        body = [rng.choice(FILLER) for _ in range(words)]
        for phrase in rng.sample(vocab, rng.randint(6, 20)):
            body[rng.randrange(len(body))] = rng.choice([phrase, phrase.title(), phrase.upper()]) + rng.choice(["", ",", "."])
        for _ in range(12):
            body[rng.randrange(len(body))] += "\n"
        mid = len(body) // 2
        text = " ".join(body[:mid]) + "\n\nRequirements:\n- " + " ".join(body[mid:])
        out.append(Job(id=f"s{i}", source="synthetic", company=f"Example {rng.randrange(80)} Labs, Inc.",
                       title=f"{rng.choice(ROLES)} Intern - {rng.choice(['Summer', 'Fall'])} 2027",
                       location=rng.choice(CITIES), description=text, apply_url=f"https://example.invalid/{i}"))
    return out


def per_call_us(fn: Callable[[Any], Any], items: list, repeat: int) -> float:
    for x in items[:20]:
        fn(x)
    runs = []
    for _ in range(repeat):
        t = time.perf_counter()
        for x in items:
            fn(x)
        runs.append((time.perf_counter() - t) / len(items) * 1e6)
    return statistics.median(runs)


def scorer(tmp: str) -> MatchingAgent:
    s = Settings(data_dir=tmp)
    s.llm.provider = "none"
    s.matching.use_llm = False
    s.matching.embedder = "hashing"
    db = Database(s.db_path)
    return MatchingAgent(s, db, ProfileAgent(CandidateProfile.load(ROOT / "profiles" / "example_profile.yaml"), db), None)


def profile_shares(agent: MatchingAgent, jobs: list[Job]) -> dict[str, float]:
    """Share of a rule-only score spent inside each candidate function (cumulative, under cProfile)."""
    p = cProfile.Profile()
    p.enable()
    for j in jobs:
        agent.score(j, use_llm=False)
    p.disable()
    st = pstats.Stats(p)
    names = ("skills_in", "job_disciplines", "embed", "required_majors", "make_dedupe_key")
    shares = dict.fromkeys(names, 0.0)
    for (_, _, name), row in st.stats.items():  # type: ignore[attr-defined]
        if name in shares:
            shares[name] = max(shares[name], row[3] / st.total_tt)  # type: ignore[attr-defined]
    return {f"share_{n}": round(v, 3) for n, v in shares.items()}


def measure(n: int, repeat: int) -> dict[str, Any]:
    """Everything for the implementation this process loaded (one per process, so memory is comparable)."""
    k = kb()
    jobs = postings(n)
    out: dict[str, Any] = {}
    t = time.perf_counter()
    k.skills_in("x")
    k.job_disciplines("x", "x")
    out["first_call_ms"] = (time.perf_counter() - t) * 1000   # builds the patterns or the trie
    out["empty_text_us"] = per_call_us(lambda j: k.skills_in(""), jobs, repeat)
    out["skills_in_us"] = per_call_us(lambda j: k.skills_in(j.description), jobs, repeat)
    out["job_disciplines_us"] = per_call_us(lambda j: k.job_disciplines(j.title, j.description), jobs, repeat)
    out["peak_rss_mb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3)
    out["dedupe_key_us"] = per_call_us(lambda j: make_dedupe_key(j.company, j.title, j.location), jobs, repeat)
    out["tokens_us"] = per_call_us(lambda j: _tokens(j.description), jobs, repeat)
    tracemalloc.start()
    for j in jobs[:20]:
        k.skills_in(j.description)
    out["python_heap_peak_kb"] = tracemalloc.get_traced_memory()[1] / 1000
    tracemalloc.stop()
    with tempfile.TemporaryDirectory() as tmp:
        agent = scorer(tmp)
        out["score_ms"] = per_call_us(lambda j: agent.score(j, use_llm=False), jobs, repeat) / 1000
        out |= profile_shares(agent, jobs)
        results = [[j.id, agent.score(j, use_llm=False).score, sorted(k.skills_in(j.description)),
                    k.job_disciplines(j.title, j.description)] for j in jobs]
    out["results_sha256"] = hashlib.sha256(json.dumps(results).encode()).hexdigest()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--repeat", type=int, default=5)
    ap.add_argument("--baseline", default="", help="a checkout of the code before the scanner, measured the same way")
    ap.add_argument("--json", default="")
    ap.add_argument("--one", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.one:
        print(json.dumps(measure(args.n, args.repeat)))
        return 0
    runs = {"python": (ROOT, "0")}
    if importlib.util.find_spec("internpilot_native"):
        runs["rust"] = (ROOT, "1")
    if args.baseline:
        runs = {"before": (Path(args.baseline).resolve(), "0")} | runs
    out = {}
    for name, (root, native) in runs.items():
        cmd = [sys.executable, __file__, "--one", "--n", str(args.n), "--repeat", str(args.repeat)]
        env = os.environ | {"INTERNPILOT_NATIVE": native, "BENCH_ROOT": str(root)}
        out[name] = json.loads(subprocess.run(cmd, env=env, capture_output=True, text=True, check=True).stdout.splitlines()[-1])
    print(f"{args.n} synthetic postings, median of {args.repeat} runs, one process per column")
    print(f"{'':26}" + "".join(f"{n:>14}" for n in out))
    for key in next(iter(out.values())):
        cells = (v[key] for v in out.values())
        print(f"{key:26}" + "".join(f"{c[:10]:>14}" if isinstance(c, str) else f"{c:>14.3f}" for c in cells))
    same = len({v["results_sha256"] for v in out.values()}) == 1
    print("scores, skills and fields identical:", same)
    if args.json:
        Path(args.json).write_text(json.dumps({"postings": args.n, "repeat": args.repeat, "results": out}, indent=1) + "\n")
    return 0 if same else 1


if __name__ == "__main__":
    raise SystemExit(main())

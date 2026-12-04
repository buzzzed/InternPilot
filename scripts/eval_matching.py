"""Matching-accuracy evaluation on hand-labeled real postings (labels stay local, in data/eval/).

    python scripts/eval_matching.py

Labels: 2 core target, 1 adjacent engineering, 0 off-target. Reports ROC-AUC (2 vs 0, and >=1 vs 0) and
NDCG for: the raw similarity signal of each embedder, and the full rubric score (no LLM) with each embedder
powering the experience component. Aggregates only.
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from internpilot.config import load_settings  # noqa: E402
from internpilot.container import build  # noqa: E402
from internpilot.embeddings import HashingEmbedder, SemanticEmbedder  # noqa: E402


def auc(scores, labels, pos, neg) -> float:
    p = [s for s, y in zip(scores, labels, strict=False) if y in pos]
    n = [s for s, y in zip(scores, labels, strict=False) if y in neg]
    wins = sum((a > b) + 0.5 * (a == b) for a in p for b in n)
    return wins / (len(p) * len(n))


def ndcg(scores, labels) -> float:
    order = sorted(range(len(scores)), key=lambda i: -scores[i])
    dcg = sum((2 ** labels[i] - 1) / math.log2(r + 2) for r, i in enumerate(order))
    ideal = sum((2 ** y - 1) / math.log2(r + 2) for r, y in enumerate(sorted(labels, reverse=True)))
    return dcg / ideal


def report(name, scores, labels):
    print(f"{name:42} AUC(2v0) {auc(scores, labels, {2}, {0}):.3f}   AUC(>=1v0) {auc(scores, labels, {1, 2}, {0}):.3f}"
          f"   NDCG {ndcg(scores, labels):.3f}")


def main() -> int:
    labels_path = ROOT / "data" / "eval" / "matching_labels.json"
    lab = json.loads(labels_path.read_text())
    lab.pop("_about", None)
    s = load_settings(str(ROOT / "config.yaml"))
    s.llm.provider = "none"
    s.matching.embedder = "hashing"  # the rubric baseline; the semantic variant is computed explicitly below
    c = build(s, llm=None)
    jobs = [c.db.get_job(j) for j in lab]
    jobs = [j for j in jobs if j]
    y = [lab[j.id] for j in jobs]
    profile_texts = [ch.text for ch in c.profile.chunks if ch.kind in {"experience", "project"}]
    print(f"{len(jobs)} labeled postings: {y.count(2)} core, {y.count(1)} adjacent, {y.count(0)} off-target\n")

    for emb in (HashingEmbedder(), SemanticEmbedder(c.db)):
        t0 = time.time()
        P = emb.embed_many(profile_texts)
        for field, texts in (("description", [j.description for j in jobs]),
                             ("title+description", [f"{j.title}\n{j.description}" for j in jobs])):
            J = emb.embed_many(texts)
            sims = J @ P.T
            top = np.sort(sims, axis=1)[:, ::-1][:, :3]
            sig = list(0.6 * top[:, 0] + 0.4 * top.mean(axis=1))
            report(f"{emb.name} similarity [{field}]", sig, y)
        print(f"   ({emb.name}: {time.time() - t0:.2f}s)")

    # (A boilerplate-stripped excerpt was tried and scored lower than plain title+description: 0.767 vs 0.779.)
    def excerpt_for_embedding(j):
        return f"{j.title}\n{j.description}"

    sem = SemanticEmbedder(c.db)
    P = sem.embed_many(profile_texts)
    J = sem.embed_many([excerpt_for_embedding(j) for j in jobs])
    top = np.sort(J @ P.T, axis=1)[:, ::-1][:, :3]
    sig = 0.6 * top[:, 0] + 0.4 * top.mean(axis=1)
    report(f"{sem.name} similarity [title+description, calibrated]", list(sig), y)

    # Calibrate on ALL postings in the database (unlabeled), not on the labels: p10 -> 0, p90 -> 1.
    every = [j for j in c.db.list_jobs(limit=5000) if len(j.description) > 300]
    A = sem.embed_many([excerpt_for_embedding(j) for j in every])
    ta = np.sort(A @ P.T, axis=1)[:, ::-1][:, :3]
    sa = 0.6 * ta[:, 0] + 0.4 * ta.mean(axis=1)
    lo, hi = np.percentile(sa, 10), np.percentile(sa, 90)
    print(f"   calibration on {len(every)} unlabeled postings: p10={lo:.3f} p90={hi:.3f}")

    print()
    base = [c.matching.score(j, use_llm=False) for j in jobs]
    report("full rubric score (current, hashing)", [r.score for r in base], y)
    swapped = []
    for r, v in zip(base, sig, strict=False):
        scaled = float(np.clip((v - lo) / (hi - lo), 0, 1))
        exp_sem = 25 * (0.35 + 0.65 * scaled)
        swapped.append(r.score - r.breakdown["experience"] + exp_sem)
    report("full rubric, semantic experience component", swapped, y)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Step 10 of the writing pipeline: a deterministic quality score, also used by scripts/benchmark_writing.py."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from ...knowledge import kb
from ..accomplishments import terms
from . import style
from .candidate import Accomplishment
from .company import EmployerBrief
from .intent import Intent

_METRIC = re.compile(r"(?<![\w.])[$€£]?\d[\d,]*(?:\.\d+)?\s*(?:%|x\b|×|ms\b|s\b|seconds?|minutes?|hours?|"
                     r"users?|tests?|records?|requests?|jobs?|workflows?|samples?|units?|parts?)?", re.I)


@dataclass
class Quality:
    factual: float          # 1 when every claim passed verify.check
    relevance: float        # answers the question asked, for this role
    depth: float            # technical depth: precise terms and method
    natural: float          # style.naturalness
    numbers: float          # verified metrics used, when the evidence has them
    company_fit: float      # the employer's own priorities connected to the work
    limits: float           # within words, characters, sentences and format
    overall: float = 0.0

    def view(self) -> dict[str, float]:
        return {k: round(v, 3) for k, v in asdict(self).items()}


def within(text: str, intent: Intent) -> bool:
    lim = intent.limits
    if len(text.split()) > lim.words or (lim.chars and len(text) > lim.chars):
        return False
    if lim.bullets:
        lines = [x for x in text.splitlines() if x.strip()]
        return bool(lines) and all(x.lstrip().startswith("- ") for x in lines) and len(lines) <= max(lim.count, 3)
    if lim.sentences and len(style.sentences(text)) > lim.sentences:
        return False
    return "\n- " not in "\n" + text


def score(text: str, intent: Intent, question: str, used: list[Accomplishment], brief: EmployerBrief,
          factual: bool) -> Quality:
    words = terms(text)
    qwords = terms(question)
    rel = min(1.0, len(words & (qwords | brief.words)) / 4) if words else 0.0
    if used:
        # The ranking already measured how well the cited evidence answers this kind of question ("led" answers
        # "leadership" though the words differ).
        qfit = max(a.scores.get("question_fit", 0) for a in used)
        role = max(a.scores.get("relevance", 0) for a in used)
        rel = max(rel, .5 * qfit + .5 * role, qfit if intent.kind in {"leadership", "teamwork", "not_on_resume",
                                                                    "hobbies"} else 0)
        if intent.kind in {"accomplishment", "technical_challenge", "bullets_ability", "strengths", "differentiation",
                           "about_you"}:
            rel = max(rel, .6)   # any cited accomplishment answers "your strongest..." by construction
    if intent.motivation:
        rel = max(rel, 1.0 if (brief.company.lower() in text.lower() or any(p.lower() in text.lower()
                                                                             for p in brief.priorities)) else rel)
    tech = kb().skills_in(text)
    depth = min(1.0, (len(tech) + len(re.findall(r"\b(using|by|with|through|instead of|so that|which)\b", text,
                                                 re.I)) * .5) / 4)
    available = any(a.metrics for a in used)
    shown = {m.group(0).strip() for m in _METRIC.finditer(text) if re.search(r"\d", m.group(0))}
    numbers = (1.0 if shown else 0.0) if available else 0.6
    fit_terms = {w for p in brief.priorities for w in terms(p)} | {w for s in brief.skills for w in terms(s)}
    fit = min(1.0, len(words & fit_terms) / 3) if fit_terms else 0.5
    natural = style.naturalness(text, bullets=intent.limits.bullets)
    lim = 1.0 if within(text, intent) else 0.0
    q = Quality(float(factual), rel, depth, natural, numbers, fit, lim)
    # Depth matters less for people questions; employer fit matters most for motivation questions.
    w_depth = .1 if intent.kind in {"leadership", "teamwork", "hobbies", "about_you"} else .2
    w_fit = .25 if intent.motivation else .13
    parts = {"rel": (.25, rel), "depth": (w_depth, depth), "natural": (.22, natural), "numbers": (.15, numbers),
             "fit": (w_fit, fit)}
    total = sum(w for w, _ in parts.values())
    q.overall = 0.0 if not factual or not lim else round(sum(w * v for w, v in parts.values()) / total, 3)
    return q

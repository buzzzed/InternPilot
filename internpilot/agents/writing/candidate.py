"""Step 3-4 and 6 of the writing pipeline: the candidate intelligence engine.

Every verified accomplishment (résumé projects and work bullets, achievements, research and leadership roles,
facts the person stated, and their own earlier essay answers) becomes an `Accomplishment` scored on ten
dimensions. Question type decides the weights (intent.WEIGHTS), and `select()` picks complementary examples when
a question asks for several. Scoring is deterministic and discipline-neutral: technical depth comes from the
shared engineering vocabulary (internpilot/knowledge/engineering.yaml, 19 fields), not from a software word list.

Nothing here writes text. Employer language can rank a fact, never create one.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction

from ...knowledge import kb
from ...models import Job
from ..accomplishments import ACTION, IMPACT, Context, Evidence, collect, quantify, terms
from ..profile import ProfileAgent
from .intent import Intent

DIMENSIONS = ("relevance", "sophistication", "complexity", "impact", "ownership", "scale", "company_fit",
              "distinctiveness", "question_fit", "evidence")

# System-level engineering work, across disciplines. Ranking signal only.
_COMPLEX = re.compile(
    r"\b(architect\w*|distributed|concurren\w*|asynchronous|async|parallel\w*|pipeline\w*|real[- ]time|"
    r"multi[- ]?\w+|end[- ]to[- ]end|integrat\w*|orchestrat\w*|fault[- ]toleran\w*|recover\w*|retr(y|ies)|"
    r"trade[- ]?offs?|optimi[sz]\w*|scal\w+|latency|throughput|bandwidth|closed[- ]loop|control (loop|system)|"
    r"feedback|calibrat\w*|tolerance\w*|finite element|fea\b|cfd|simulat\w*|model(l)?ing|verification|validation|"
    r"test (bench|rig|campaign|harness)|firmware|driver|protocol|register|interrupt|timing|signal|"
    r"thermal|structural|load\w*|stress|fatigue|kinetics|reactor|process (design|control)|yield|scale[- ]up|"
    r"regulatory|fda|iso \d+|failure (mode|analysis)|root[- ]cause|debug\w*|diagnos\w*|instrument\w*)\b", re.I)
_LEAD = re.compile(r"^(?:I )?(led|owned|founded|co-founded|started|initiated|organized|mentored|managed|"
                   r"coordinated|directed|launched|spearheaded|chaired|co-led)\b|^(?:I )?ran (a|an|the|our) "
                   r"(team|club|chapter|meeting|workshop|program|event|session|crew|group)|\b(team of \d+|"
                   r"led (a|an|the|\d+)|mentored|president|captain|founder|lead\b|chaired|chair of|(?-i:[A-Z]\w+ Chair))\b", re.I)
_SOLO = re.compile(r"^(?:I )?(built|designed|architected|engineered|developed|created|wrote|implemented|"
                   r"invented|prototyped|programmed|derived|modeled|fabricated|machined|assembled|wired|"
                   r"optimized|reduced|cut|improved|increased|automated|debugged|integrated|validated|tested|"
                   r"characterized|deployed|shipped|trained|benchmarked)\b", re.I)
_SHARED = re.compile(r"^(?:I )?(helped|assisted|contributed|supported|participated|collaborated|worked with|"
                     r"was part of|co-?)\b", re.I)
_SCALE = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(k|m|million|thousand|billion)?\s*\+?\s*(users?|requests?|"
                    r"records?|rows|devices?|nodes?|servers?|customers?|students?|tests?|samples?|parts?|units?|"
                    r"documents?|postings?|jobs?|applications?|queries|transactions?|experiments?|trials?|"
                    r"engineers?|members?|volunteers?|people|teams?)\b", re.I)
_PROD = re.compile(r"\b(production|deployed|in use|shipped|launched|customers?|users?|field(ed)?|manufactur\w*)\b",
                   re.I)
_TEAM = re.compile(r"\b(team|teammates?|collaborat\w*|cross-functional|with (\d+|two|three|four) (other )?"
                   r"(engineers|students|members)|partnered|together|stakeholders?)\b", re.I)
_CHALLENGE = re.compile(r"\b(fail\w*|bug|issue|problem|unreliable|intermittent|flaky|broke|crash\w*|timeout|"
                        r"race|root[- ]cause|debug\w*|diagnos\w*|from \d[\d.,%$ ]* to|instead of|switch(ed|ing) to|"
                        r"trade[- ]?off|constraint|limit\w*)\b", re.I)
_AI = re.compile(r"\b(ai|llms?|agent\w*|machine learning|ml|(?:language|ml|ai|neural|learned|vision) models?|neural|transformer|inference|rag|retrieval|"
                 r"embedding\w*|prompt\w*|fine[- ]tun\w*|nemotron|claude|gpt|pytorch|tensorflow|tokeni[sz]\w*|"
                 r"evaluation|evals?)\b", re.I)
_NUMBER = re.compile(r"(?<![\w.])[$€£]?\d[\d,]*(?:\.\d+)?(?:%|x|×)?")


@dataclass(frozen=True)
class Metric:
    """A number the candidate may state: copied from a fact, or derived exactly from one explicit pair."""
    text: str          # "98%", "$0.0004", "5.9x"
    derived: bool = False
    basis: str = ""    # the fact sentence it comes from


@dataclass(eq=False)
class Accomplishment:
    id: str                         # E1, E2, ... in prompts and citations
    evidence: Evidence
    kind: str                       # project | work | leadership | research | achievement | stated | verified
    record: str                     # the project or role it belongs to (several bullets share one record)
    skills: frozenset[str]
    metrics: tuple[Metric, ...]
    scores: dict[str, float] = field(default_factory=dict)
    score: float = 0.0

    @property
    def fact(self) -> str:
        return self.evidence.fact

    @property
    def title(self) -> str:
        return self.evidence.title


def _kind(ev: Evidence, pa: ProfileAgent) -> str:
    if ev.source == "verified answer":
        return "verified"
    if ev.source == "stated fact":
        return "stated"
    if ev.source == "achievement":
        return "achievement"
    if ev.record.startswith("work:"):
        i = int(ev.record.split(":")[1])
        x = pa.p.experience[i] if i < len(pa.p.experience) else None
        etype = (x.employment_type if x else "").lower()
        title = (x.title if x else "").lower()
        if "research" in etype or "research" in title:
            return "research"
        if "leadership" in etype or re.search(r"president|captain|lead|chair|founder|officer", title):
            return "leadership"
        return "work"
    return "project"


def metrics_of(fact: str) -> tuple[Metric, ...]:
    """Numbers a fact states, plus exact derivations (Codex's `quantify` and an exact speed-up ratio)."""
    out = [Metric(m.group(0).rstrip(".,"), False, fact) for m in _NUMBER.finditer(fact)]
    derived = quantify(fact)
    if derived != fact:
        extra = set(_NUMBER.findall(derived)) - set(_NUMBER.findall(fact))
        out += [Metric(x.rstrip(".,"), True, fact) for x in extra]
    # "from 10 s to 2 s" (time going down) -> "5x faster" only when the ratio is exact to one decimal.
    for m in re.finditer(r"from (\d+(?:\.\d+)?)\s*(ms|s|seconds?|minutes?|hours?) to (\d+(?:\.\d+)?)\s*\2", fact,
                         re.I):
        a, b = Fraction(m.group(1)), Fraction(m.group(3))
        if b and a > b and ((a / b) * 10).denominator == 1:
            ratio = a / b
            text = f"{int(ratio)}x" if ratio.denominator == 1 else f"{float(ratio):.1f}x"
            out.append(Metric(text, True, fact))
    seen: dict[str, Metric] = {}
    for x in out:
        seen.setdefault(x.text, x)
    return tuple(seen.values())


def extract(pa: ProfileAgent, job: Job) -> list[Accomplishment]:
    """Every verified accomplishment for this candidate. Codex's `collect` already filters unsafe or avoided text."""
    rows = collect(pa, job)
    # Research or leadership entries in education notes or honors count too, when phrased as something done.
    for e in pa.p.education:
        for note in [*e.notes, *e.honors]:
            if ACTION.match(note.strip()) and len(note) <= 400:
                rows.append(Evidence(e.school, note, "resume", record=f"edu:{e.school}"))
    out = []
    for n, ev in enumerate(dict.fromkeys(rows), 1):
        text = f"{ev.fact} {ev.tech}"
        out.append(Accomplishment(f"E{n}", ev, _kind(ev, pa), ev.record or ev.title or f"fact:{n}",
                                  frozenset(kb().skills_in(text)), metrics_of(ev.fact)))
    return out


def _ratio(x: float, cap: float) -> float:
    return max(0.0, min(1.0, x / cap))


def score(items: list[Accomplishment], intent: Intent, context: Context, priorities: set[str],
          question: str) -> list[Accomplishment]:
    """Score every accomplishment on the ten dimensions (0..1 each) and weight them for this question."""
    vocab = [terms(a.fact + " " + a.evidence.tech + " " + a.title) for a in items]
    counts = Counter(w for words in vocab for w in words)
    skill_counts = Counter(s for a in items for s in a.skills)
    qwords = terms(question)
    weights = intent.weights
    total = sum(weights.values()) or 1
    for a, words in zip(items, vocab, strict=True):
        fact = a.fact
        related = {r for s in a.skills for r in kb().related_to(s)}
        relevance = _ratio(len(words & context.role) + 2 * len((words | a.skills) & context.focus)
                           + min(2, len(a.skills & context.related) + len(related & context.focus)), 5)
        precision = len(re.findall(r"\b(?:[A-Z]{2,}\d*|\w+[A-Z]\w+|\w+-\w+|\d+-bit)\b", fact))
        sophistication = _ratio(len(a.skills) + 0.5 * precision + (1 if a.evidence.tech else 0), 5)
        depth = len(re.findall(r"\b(?:using|via|through|by|across|while|with|instead of|to prevent|so that)\b",
                               fact, re.I))
        complexity = _ratio(len(set(m.group(0).lower() for m in _COMPLEX.finditer(fact))) + 0.5 * depth, 4)
        pct = bool(re.search(r"\d\s*%|\d(?:\.\d+)?\s*[x×]\b|[$€£]\d", fact))
        before_after = bool(re.search(r"\bfrom\b[^.]{0,40}\bto\b", fact)) and bool(a.metrics)
        impact = 1.0 if (pct and (before_after or len(a.metrics) >= 2)) else .85 if pct else \
            .6 if a.metrics and IMPACT.search(fact) else .3 if a.metrics else 0.
        ownership = 1.0 if _LEAD.search(fact) else .3 if _SHARED.match(fact) else .75 if _SOLO.match(fact) else \
            .5 if ACTION.match(fact) else .2
        if a.kind == "leadership":
            ownership = max(ownership, .8)
        sizes = [float(m.group(1).replace(",", "")) * {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6,
                                                         "billion": 1e9}.get((m.group(2) or "").lower(), 1)
                 for m in _SCALE.finditer(fact)]
        scale = max([_ratio(len(str(int(s))), 6) for s in sizes] + [.5 if _PROD.search(fact) else 0.])
        company_fit = _ratio(len((words | a.skills) & priorities) + .5 * len(words & context.company), 3)
        distinct = _ratio(sum(counts[w] == 1 for w in words) + 2 * sum(skill_counts[s] == 1 for s in a.skills), 8)
        qfit = _ratio(len(words & qwords) + len(a.skills & kb().skills_in(question)) * 2, 3)
        if intent.kind == "leadership":
            qfit = max(qfit, 1.0 if _LEAD.search(fact) else .6 if a.kind == "leadership" else 0.)
        elif intent.kind == "teamwork":
            qfit = max(qfit, 1.0 if _TEAM.search(fact) else .4 if _LEAD.search(fact) else 0.)
        elif intent.kind == "technical_challenge":
            qfit = max(qfit, _ratio(len(_CHALLENGE.findall(fact)), 2))
        elif intent.kind == "ai_experience":
            qfit = max(qfit, _ratio(len(_AI.findall(fact)) + len(_AI.findall(a.evidence.tech)), 2))
        elif intent.kind == "not_on_resume":
            qfit = 1.0 if a.kind in {"verified", "stated"} or a.evidence.source not in {"resume", "experience"} else 0.
        evidence = {"work": 1., "project": .95, "research": 1., "leadership": 1., "achievement": .9,
                    "stated": .9, "verified": .85}[a.kind] * (1. if a.evidence.source in {"resume", "experience"} else .9)
        a.scores = dict(relevance=relevance, sophistication=sophistication, complexity=complexity, impact=impact,
                        ownership=ownership, scale=scale, company_fit=company_fit, distinctiveness=distinct,
                        question_fit=qfit, evidence=evidence)
        a.score = round(100 * sum(weights[d] * a.scores[d] for d in DIMENSIONS) / total, 2)
    # A large number on an unrelated task cannot displace a direct match for the role (Codex's rule, kept).
    if any(a.scores["relevance"] >= .4 for a in items) and intent.kind not in {"leadership", "teamwork", "hobbies"}:
        for a in items:
            if a.scores["relevance"] < .2:
                a.score = round(a.score * .7, 2)
    return sorted(items, key=lambda a: (-a.score, a.id))


def eligible(items: list[Accomplishment], intent: Intent, question: str) -> list[Accomplishment]:
    """Accomplishments that can answer this kind of question at all (a leadership answer needs led work, and a
    question naming a technology needs evidence that uses it)."""
    asked = kb().skills_in(question)
    if intent.kind == "ai_experience":
        # "AI or machine learning" names the field, not a tool: LLM, RAG or agent work answers it (_AI below).
        asked -= {"machine learning", "artificial intelligence", "deep learning", "ai", "llm", "agents"}
    if asked and not intent.motivation:
        any_of = bool(re.search(r"\bor\b|/|any of|either", question, re.I))
        items = [a for a in items if (asked & a.skills if any_of else asked <= a.skills)]
    if intent.kind == "leadership" and not re.search(r"teamwork|collaborat", question, re.I):
        # Leading, not only doing the work alone: a lead verb or a leadership role.
        return [a for a in items if a.kind == "leadership" or _LEAD.search(a.fact)]
    if intent.kind == "teamwork":
        return [a for a in items if a.scores.get("question_fit", 0) >= .4]
    if intent.kind == "not_on_resume":
        return [a for a in items if a.scores.get("question_fit", 0) == 1.0]
    if intent.kind == "ai_experience":
        return [a for a in items if a.scores.get("question_fit", 0) >= .5]
    return items


def select(items: list[Accomplishment], count: int, *, per_record: int = 2) -> list[Accomplishment]:
    """Strongest first, then complementary picks: a different project or role, different skills, and a
    dimension the earlier picks are weak on (maximal marginal relevance)."""
    chosen: list[Accomplishment] = []
    pool = list(items)
    while pool and len(chosen) < count:
        def gain(a: Accomplishment) -> float:
            if not chosen:
                return a.score
            same_record = sum(c.record == a.record for c in chosen)
            overlap = max(len(a.skills & c.skills) / max(1, len(a.skills | c.skills)) for c in chosen)
            covered = {d: max(c.scores[d] for c in chosen) for d in DIMENSIONS}
            novelty = sum(max(0., a.scores[d] - covered[d]) for d in ("impact", "ownership", "complexity", "scale"))
            return a.score - 25 * same_record - 15 * overlap + 10 * novelty
        best = max(pool, key=gain)
        pool.remove(best)
        if sum(c.record == best.record for c in chosen) >= per_record:
            continue
        chosen.append(best)
    return chosen


def records(items: list[Accomplishment], chosen: list[Accomplishment], limit: int = 3) -> list[Accomplishment]:
    """Supporting bullets from the chosen records (method and result often sit in separate bullets)."""
    keep = {c.record for c in chosen}
    extra = [a for a in items if a.record in keep and a not in chosen]
    return [*chosen, *extra[:limit]]

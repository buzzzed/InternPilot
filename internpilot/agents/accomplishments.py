"""Evidence selection and local draft evaluation. Employer language can rank a fact, never create one."""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from ..knowledge import kb
from ..models import Job, norm_company
from ..security import sanitize_untrusted
from ..sources import directory
from .profile import ProfileAgent

IMPORTANT = re.compile(r"accomplish|exceptional ability|achievement|most proud|proudest|technical (?:experience|"
                       r"challenge|project|contribution)|engineering challenge|leadership|project you", re.I)
LEAD = re.compile(r"leadership|initiative|ownership|led a team|mentored|teamwork", re.I)
ACTION = re.compile(r"^(?:I )?(built|created|developed|reduced|cut|lowered|decreased|improved|increased|"
                    r"optimized|implemented|designed|wrote|led|owned|launched|shipped|initiated|automated|"
                    r"mentored|maintained|tested|validated|processed|scaled|trained|achieved|saved|deployed|"
                    r"debugged|collaborated|co-led|helped|contributed|integrated|analyzed|measured|managed|"
                    r"architected|engineered|delivered|introduced|coordinated|refactored|evaluated|ran|modeled|modelled|"
                    r"redesigned|characterized|characterised|prepared|programmed|simulated|assembled|fabricated|"
                    r"machined|calibrated|drafted|surveyed|inspected|sampled|conducted|performed|organized|"
                    r"researched|investigated|prototyped|sized|calculated|computed|mapped|documented|installed|"
                    r"configured|wired|synthesized|estimated|planned|reviewed|benchmarked|profiled|ported)\b", re.I)
IMPACT = re.compile(
    r"(?<![\w.])(?:[$€£]\d+(?:\.\d+)?|\d[\d,]*(?:\.\d+)?(?:%|[x×]|\s*(?:ms|s|gb|mb|seconds?|users?|"
    r"requests?|tests?|scripts?|records?|devices?|hours?|minutes?|workflows?|agents?|samples?|jobs?|reports?|"
    r"cases?|pipelines?|transactions?|nodes?|services?|deployments?|volunteers?|teams?|engineers?|"
    r"students?|queries|examples?|customers?|builds?)\b))", re.I)
STOP = set("with and that the can our for from into your this using you are will work about their was they "
           "one have who what how when did were had through has help there more used use which new all where "
           "would position role intern internship team engineering engineer experience technical projects project "
           "built build please describe tell software company ability exceptional two three things bullets".split())


def terms(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z0-9+#-]*", text.lower()) if len(w) > 2 and w not in STOP}


@lru_cache(maxsize=1)
def _sources() -> dict[str, set[str]]:
    try:
        data = json.loads((Path(__file__).parents[1] / "knowledge/engineering_sources.json").read_text())
    except (OSError, ValueError):
        return {}  # Optional public context must not interrupt an application.
    return {company: set().union(*(v.split() for v in pages.values())) - STOP for company, pages in data.items()}


@dataclass(frozen=True)
class Context:
    role: set[str]
    company: set[str]
    question: set[str]
    focus: set[str]
    related: set[str]

    @classmethod
    def read(cls, job: Job, question: str) -> Context:
        clean, flags = sanitize_untrusted(job.description or "")
        posting = terms(clean) if not flags else set()
        official = _sources().get(directory.canonical(job.company), set())
        knowledge = kb()
        title = terms(job.title)
        focus = knowledge.skills_in(job.title)
        related = {alias for skill in focus for alias in knowledge.related_to(skill)}
        for area in knowledge.areas:
            words = knowledge.area_words(area)
            if any(f" {w.strip()} " in f" {job.title.lower()} " for w in words):
                related.update(knowledge.canonical(w.strip()) for w in words)
        return cls(title | posting, official | (title & posting), terms(question), title | focus, related)


# The order is role, complexity, impact, ownership, company alignment, differentiation.
def weights(question: str) -> tuple[int, ...]:
    if LEAD.search(question):
        return (25, 10, 15, 35, 10, 5)
    if re.search(r"technical|engineering challenge|performance|optimization", question, re.I):
        return (25, 30, 25, 10, 5, 5)
    return (30, 20, 20, 15, 10, 5)


_VALUE = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_UNIT = r"(?:ms|milliseconds?|seconds?|minutes?|hours?|GB|MB|requests/s|requests per second|tests?|users?|records?|%)"
_MS = {"ms": 1, "millisecond": 1, "second": 1000, "minute": 60_000, "hour": 3_600_000}
_CHANGE = re.compile(
    rf"\b(?P<verb>reduced|cut|decreased|lowered|increased|raised|grew) (?P<what>[^,;.!?\d]{{1,90}}?) "
    rf"from (?P<currency>[$€£]?)(?P<a>{_VALUE})\s*(?P<u>{_UNIT})? to "
    rf"(?P=currency)(?P<b>{_VALUE})\s*(?P<v>{_UNIT})?(?=[.,;]?(?:$| (?:by|using|while|with|through|across|for|on|in|after|over|within)\b))", re.I)


def quantify(text: str) -> str:
    """Derive exact changes within one explicit baseline/result pair. Never round or infer units."""
    match = _CHANGE.search(text)
    if not match:
        return text
    m = match.groupdict("")
    if (not (m["currency"] or m["u"]) or re.search(r"\bby\b", m["what"], re.I) or
            re.search(r"\b(?:not|could|target|goal|would|estimated|roughly|approximately|aim|planned|expected)\b", text, re.I)):
        return text
    a, b = (Fraction(m[k].replace(",", "")) for k in ("a", "b"))
    if m["u"] != m["v"]:
        # Explicit time units have exact conversions. Do not guess a currency or a storage convention.
        u, v = (unit if unit == "ms" else unit.removesuffix("s") for unit in (m["u"], m["v"]))
        if m["currency"] or u not in _MS or v not in _MS:
            return text
        a, b = a * _MS[u], b * _MS[v]
    if a == 0 or a == b or (a > b) != (m["verb"].lower() in {"reduced", "cut", "decreased", "lowered"}):
        return text
    delta = abs(b - a) * (1 if m["u"] == "%" else 100 / a)
    if (delta * 100).denominator != 1:
        return text
    amount = f"{int(delta * 100) // 100}.{int(delta * 100) % 100:02d}".rstrip("0").rstrip(".")
    suffix = (" percentage point" if delta == 1 else " percentage points") if m["u"] == "%" else "%"
    return text[:match.end("what")] + f" by {amount}{suffix}," + text[match.end("what"):]


@dataclass(frozen=True)
class Evidence:
    title: str
    fact: str
    source: str
    tech: str = ""
    record: str = ""

    def sentence(self) -> str:
        text = quantify(self.fact).strip().rstrip(".")
        # Deterministic edits preserve the actor and object. Do not upgrade contributions to ownership.
        text = re.sub(r"^I was able to (build|write|create|design|develop|reduce|implement|test)\b",
                      lambda m: "I " + {"build": "built", "write": "wrote", "create": "created", "design": "designed",
                                       "develop": "developed", "reduce": "reduced", "implement": "implemented",
                                       "test": "tested"}[m[1]], text)
        text = re.sub(r"\bin order to\b", "to", text)
        method = re.fullmatch(r"Using ([^,.;]+), I (reduced|cut|increased|lowered|improved) (.+)", text)
        if method:
            text = f"I {method[2]} {method[3]} using {method[1]}"
        # "Automated tests covered ..." and "Reduced costs enabled ..." are noun phrases.
        noun = re.search(r"^(?:automated|reduced|increased|improved|distributed|optimized) .{1,55} "
                         r"(?:covered|enabled|allowed|were|was|have|saved|cut|helped|resulted|led|reduced|ran)\b", text, re.I)
        if ACTION.match(text) and not text.startswith("I ") and not noun:
            text = "I " + text[0].lower() + text[1:]
        return text + "."


def writing_memory(pa: ProfileAgent, job: Job) -> list[dict]:
    from .resolver import verified_memory

    company = norm_company(job.company)
    return [r for r in verified_memory(pa, pa.db) if not r.get("sensitive")
            and ((r["scope"] == "general" and r.get("reusable")) or
                 (company and r["scope"] == "company:" + company))]


def collect(pa: ProfileAgent, job: Job) -> list[Evidence]:
    p = pa.p
    rows = [Evidence(pr.name, b, pr.source or "resume", " ".join(pr.tech), f"project:{i}")
            for i, pr in enumerate(p.projects) for b in pr.bullets]
    # A role without an employer name (a founder's own venture) is titled by the role alone, never "X at ".
    rows += [Evidence(" at ".join(part for part in (x.title.strip(), x.company.strip()) if part), b, "experience",
                      record=f"work:{i}")
             for i, x in enumerate(p.experience) for b in x.bullets]
    rows += [Evidence("", b, "achievement") for b in p.achievements]
    rows += [Evidence("", f.text, "stated fact") for f in pa.facts.stated.facts
             if f.topic.startswith(("project.", "experience.", "achievement.")) and f.source == "user"]
    for memory in writing_memory(pa, job):
        if memory["legacy"] or memory["category"] not in {"personal", "other", "skills", "accomplishment"}:
            continue
        question, answer = memory["question"], memory["answer"]
        if re.search(r"\b(hypothetical|if|imagine|suppose|would|could|might|fictional|future|sample|ideal|planned)\b",
                     question + " " + answer, re.I):
            continue
        if (IMPORTANT.search(question) or re.search(r"project|impact|performance|benchmark", question, re.I)) and ACTION.match(answer):
            rows.append(Evidence("", answer, "verified answer"))
    avoid = [a.casefold() for a in p.writing.avoid if a.strip()]
    return [r for r in dict.fromkeys(rows) if r.fact.strip() and len(r.fact) <= 700 and len(r.title) <= 180
            and not any(a in r.fact.casefold() for a in avoid)
            and not re.search(r"passionate about|excited about this|great fit|rapidly evolving", r.fact, re.I)
            and not sanitize_untrusted(r.title + " " + r.fact + " " + r.tech)[1]
            and not re.search(r"[<>@]|https?://|\b(?:password|passport|salary|disability|sponsorship)\b", r.title + " " + r.fact, re.I)]


@dataclass(frozen=True)
class Ranked:
    evidence: Evidence
    score: float
    features: tuple[float, ...]


def rank(rows: list[Evidence], context: Context, question: str) -> list[Ranked]:
    vocabulary = [terms(r.fact + " " + r.tech + " " + r.title) for r in rows]
    counts = Counter(word for words in vocabulary for word in words)
    result = []
    for row, words in zip(rows, vocabulary, strict=True):
        fact = row.fact
        # Use the same engineering vocabulary as matching, for ranking only. A related skill
        # never goes into the evidence or changes the words a candidate can claim.
        skills = kb().skills_in(row.fact + ", " + row.tech)
        overlap = (len(words & context.role) + 2 * len(words & context.question)
                   + 2 * len((words | skills) & context.focus) + min(2, 2 * len(skills & context.related)))
        depth = len(re.findall(r"\b(?:using|via|through|by|across|while|with|to prevent|instead of)\b", fact, re.I))
        precision = len(re.findall(r"\b(?:[A-Z]{2,}|\w+[A-Z]\w+|\w+-\w+)\b", fact))
        ownership = bool(re.search(r"^(?:I )?(led|owned|mentored|initiated|managed|coordinated|founded|co-led)\b", fact, re.I))
        metrics = bool(IMPACT.search(fact)) or quantify(fact) != fact
        features = (min(1., overlap / 3), min(1., (depth + precision + bool(row.tech)) / 4),
                    1. if metrics and re.search(r"[%$]|\bfrom\b", fact) else .8 if metrics else 0.,
                    1. if ownership else .55 if ACTION.match(fact) else 0.,
                    min(1., len(words & context.company) / 2),
                    min(1., sum(counts[w] == 1 for w in words) / 8))
        score = sum(w * f for w, f in zip(weights(question), features, strict=True))
        result.append(Ranked(row, score, features))
    return sorted(result, key=lambda r: -r.score)


@dataclass(frozen=True)
class Evaluation:
    factual: bool
    technical: float = 0
    quantitative: float = 0
    relevance: float = 0
    terminology: float = 0
    specificity: float = 0
    differentiation: float = 0
    natural: float = 0
    concise: float = 0

    @property
    def score(self) -> float:
        if not self.factual:
            return -1
        return sum((self.technical, self.quantitative, self.relevance, self.terminology,
                    self.specificity, self.differentiation, self.natural, self.concise))


def evaluate(text: str, selected: list[Ranked], context: Context, *, bullets: bool) -> Evaluation:
    """A draft is assembled from complete claims. A copied number with a different subject fails too."""
    expected = render(selected, bullets)
    if not selected or len(selected) > 3 or text != expected or len(set(text.splitlines())) != len(text.splitlines()):
        return Evaluation(False)
    lead = selected[0]
    words = terms(text)
    features = [r.features for r in selected]
    length = len(text.split())
    return Evaluation(True, max(f[1] for f in features), lead.features[2],
                      lead.score / 100, min(1., len(words & (context.role | context.company)) / 3),
                      min(1., sum(bool(r.evidence.title) + bool(IMPACT.search(r.evidence.fact)) for r in selected) / 3),
                      max(f[5] for f in features), float(not re.search(r"passionate|excited about|great fit|rapidly evolving|[—]", text, re.I)),
                      min(1., 32 * len(selected) / max(1, length)))


def render(selected: list[Ranked], bullets: bool) -> str:
    parts = []
    for item in selected:
        row = item.evidence
        if bullets:
            label = f"{row.title}: " if row.title else ""
            parts.append(f"- {label}{quantify(row.fact)}")
        else:
            parts.append(row.sentence())
    return ("\n" if bullets else " ").join(parts)


def best_draft(ranked: list[Ranked], context: Context, max_words: int, max_chars: int | None,
               *, bullets: bool, count: int, plans: list[list[int]] | None = None) -> str | None:
    """Compare model-selected and local orders within the same budget. No free-form text enters a claim."""
    relevant = any(r.features[0] >= 2 / 3 for r in ranked)
    choices = list(plans or [])
    for start in range(min(6, len(ranked))):
        order = [start] + [i for i in range(len(ranked)) if i != start]
        choices.append(order)
    best, high = None, -1.
    for order in choices:
        selected: list[Ranked] = []
        seen: set[str] = set()
        for i in order:
            if not 0 <= i < len(ranked):
                continue
            item = ranked[i]
            if relevant and not selected and item.features[0] == 0:
                continue  # A large number on an unrelated task cannot displace a direct role match.
            key = item.evidence.title or item.evidence.fact
            if key in seen or any(x.evidence.fact == item.evidence.fact for x in selected):
                continue
            text = render([*selected, item], bullets)
            if len(text.split()) > max_words or (max_chars and len(text) > max_chars):
                continue
            selected.append(item)
            seen.add(key)
            if len(selected) == count:
                break
        if len(selected) != count:
            continue
        # A result and its implementation can be separate bullets on the same record. Preserve
        # that boundary even if another employer or project has exactly the same display name.
        variants = [selected]
        lead = selected[0].evidence
        if count == 1 and not bullets and lead.record:
            for support in ranked:
                other = support.evidence
                if other.record != lead.record or other.fact == lead.fact or not ACTION.match(other.fact):
                    continue
                if not (terms(other.fact) & (context.role | context.question | terms(lead.fact))):
                    continue
                variants.append([*selected, support])
        for variant in variants:
            text = render(variant, bullets)
            if len(text.split()) > max_words or (max_chars and len(text) > max_chars):
                continue
            grade = evaluate(text, variant, context, bullets=bullets)
            if grade.factual and grade.score > high:
                best, high = text, grade.score
    return best


def review_prose(text: str, pa: ProfileAgent, job: Job, question: str) -> Evaluation:
    """Do not use a bag of numbers as proof. Each applicant claim needs its own source sentence."""
    rows = collect(pa, job)
    context = Context.read(job, question)
    # No GPA transfers, converted units, changed verbs, or company accomplishments as personal claims.
    verified = {v.rstrip(".") for row in rows for v in (row.fact, row.sentence(), quantify(row.fact))}
    verified.update(f.text.rstrip(".") for f in pa.facts.facts
                    if f.topic.startswith(("interests", "education.coursework", "skills.", "languages.")))
    verified.update(v.rstrip(".") for v in (pa.p.summary, *pa.p.interests) if v)
    if any(a.strip() and a.casefold() in text.casefold() for a in pa.p.writing.avoid):
        return Evaluation(False)
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])|\n+", text.strip())
    hits = []
    closed = False
    for sentence in sentences:
        line = sentence.strip().removeprefix("- ").rstrip(".")
        if closed:
            return Evaluation(False)
        if line in verified:
            hits.append(line)
            continue
        # Allow a forward-looking close in the language of the posting. No new history or metrics.
        closed = True
        if line == "I'd like to build on that work in this role":
            continue
        wish = re.fullmatch(r"i(?:'d like| would like| want| hope) to (?:work on|learn about|contribute to|"
                            r"apply this to|help with) ([\w +#-]+)", line.casefold())
        if (not wish or len(wish[1].split()) > 5 or re.search(r"\d|\b(i|my|me|we|have|am|led|built|your|our|and|with)\b", wish[1])
                or wish[1] not in (job.title + "\n" + job.description).casefold() or not terms(wish[1]) & terms(" ".join(hits))):
            return Evaluation(False)
    if not hits or len(hits) > 3 or len(hits) != len(set(hits)):
        return Evaluation(False)
    words = terms(text)
    return Evaluation(True, min(1., len(words & terms(" ".join(r.tech for r in rows))) / 3),
                      float(bool(IMPACT.search(hits[0]))), min(1., len(words & context.role) / 3),
                      min(1., len(words & context.company) / 2), min(1., len(words) / 12),
                      min(1., len(words - context.role) / 10), float(text.startswith("I ")),
                      min(1., 35 * len(hits) / max(1, len(text.split()))))

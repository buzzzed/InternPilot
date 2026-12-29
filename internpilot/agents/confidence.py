"""How sure InternPilot is about one answer it is entering (decision 082).

Pure: evidence in, a level with plain-English reasons out. Nothing here reads the database, the page or a model, and
nothing asks a model how sure it is. The score only ranks answers against each other. It is not a probability, so it
is never shown to a person as a percentage.

Confidence can only add caution: callers use it to hold or ask, never to skip a rule, a check or a Submit gate.
Reasons never contain the question or the answer; on a sensitive question they are one fixed sentence, because even
"disagrees with your profile" says something about it.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal, Protocol

Level = Literal["high", "medium", "low"]
Source = Literal["saved_exact", "saved_loose", "profile", "rule", "standing", "resume", "model", "essay", "assumed",
                 "unknown"]
Fit = Literal["exact", "contained", "extra", "similar", "first"]   # how the answer landed on one of the form's options

# Starting score by source. Tuned on synthetic profiles only (docs/benchmarks/confidence.md).
BASE: dict[str, float] = {"saved_exact": 0.95, "profile": 0.92, "rule": 0.90, "standing": 0.90, "resume": 0.84, "saved_loose": 0.64,
                          "model": 0.64, "essay": 0.60, "assumed": 0.70, "unknown": 0.55}
SAID: dict[str, str] = {
    "saved_exact": "You answered this exact question before", "profile": "Comes straight from your profile",
    "rule": "Follows from facts in your profile",
    "standing": "You set this answer for every employer", "resume": "Based on the skills in your résumé",
    "saved_loose": "Reuses your answer to a similar question",
    "model": "Worked out by AI from your verified facts", "essay": "Written by AI from your verified facts",
    "assumed": "Not stated in your profile, so InternPilot gave the usual answer",
    "unknown": "Where this answer came from was not recorded"}
SENSITIVE_REASON = "A personal question: check that this is true for you"


class Limits(Protocol):
    """The thresholds in config.py (application.confidence)."""
    high: float
    medium: float
    loose_semantic: float
    loose_lexical: float
    loose_gap: float
    option_similarity: float


@dataclass(frozen=True)
class Evidence:
    source: Source = "unknown"
    # a saved answer to a similar question
    similarity: float | None = None      # to the question it was saved for
    semantic: bool = False               # measured by the embedding model (else by word hashing: another scale)
    one_topic: bool = False              # matched by topic alone (salary, relatives...), whatever the wording
    reworded: bool = False               # each question has words the other lacks ("weekends" / "weekdays")
    gap: float | None = None             # to the next-best saved question that has a different answer
    # a model's answer
    direct: bool | None = None           # the cited facts state it (None: no cited fact could be re-read)
    cached: bool = False
    options_seen: bool = True            # a choice was made with the form's options in view
    # how it was entered
    fit: Fit = "exact"
    fit_similarity: float = 1.0
    overstated: bool = False             # the form's choice claims a fact the answer does not ("Yes, I already live there")
    dropped: bool = False                # part of a multi-part answer matched no option
    repaired: bool = False               # the first answer matched no option, so another was worked out
    absent: bool = False                 # a "No" only because the résumé does not mention the skill
    quality: float | None = None         # a written answer's existing quality score
    note: str = ""                       # why an assumed answer was given (never the question or the answer)
    # what else is known
    conflict: bool = False               # another source allowed for this question says something different
    confirmed: bool = False              # the person settled exactly this answer against exactly that conflict
    sensitive: bool = False


@dataclass(frozen=True)
class Confidence:
    level: Level
    score: float
    reasons: list[str] = field(default_factory=list)


def assess(ev: Evidence, limits: Limits) -> Confidence:
    score, why = BASE[ev.source], [SAID[ev.source]]
    doubts: list[str] = []
    cap = 1.0

    def limit(to: float, reason: str) -> None:
        nonlocal cap
        cap = min(cap, to)
        doubts.append(reason)

    held = limits.high - 0.05          # the most an answer with a real doubt can score: medium
    weak = max(0.0, limits.medium - 0.15)   # contradicted or barely matching: low

    if ev.source == "saved_loose":
        strong = limits.loose_semantic if ev.semantic else limits.loose_lexical
        if ev.gap is not None and ev.gap < limits.loose_gap:
            limit(weak, "Your saved answers to similar questions disagree")
        elif ev.one_topic:
            doubts.append("Matched by topic, not by wording")
        elif ev.similarity is not None and ev.similarity >= strong and not ev.reworded:
            score = limits.high + 0.04
        else:
            doubts.append("The wording is different from the question you answered")
    elif ev.source == "model":
        if ev.direct:
            score = limits.high + 0.04
            why.append("The facts it relied on say this directly")
        elif ev.direct is None:
            score -= 0.06
            doubts.append("The facts it relied on could not be checked again")
        else:
            doubts.append("It is a conclusion, not something your facts state")
        if ev.cached:
            score -= 0.03
            why.append("Reused from an earlier application")
        if not ev.options_seen:
            limit(held, "It was worked out before the form's choices could be read")
    elif ev.source == "essay":
        doubts.append("Read it before it is sent")
        if ev.quality is not None:
            score += 0.1 * (max(0.0, min(1.0, ev.quality)) - 0.5)   # orders essays; never makes one high
        cap = min(cap, held)

    if ev.source == "assumed" and ev.note:
        doubts.append(ev.note)
    if ev.absent:
        limit(held, "Your résumé doesn't mention it, which may not mean no")
    if ev.repaired:
        score -= 0.06
        limit(held, "The first answer did not fit the form, so another choice was made")
    if ev.fit == "similar":
        close = ev.fit_similarity >= limits.option_similarity
        limit(held if close else weak, "The form's choice is worded differently" if close
              else "No choice on the form clearly matches")
    elif ev.overstated:
        limit(weak, "The form's choice claims something your profile does not say")
    elif ev.fit == "extra":
        limit(held, "The form's choice says more than your answer does")
    elif ev.fit == "first":
        limit(held, "Several choices fit and the first one was picked")
    if ev.dropped:
        limit(held, "Part of the answer matched no choice on the form")
    if ev.conflict and not ev.confirmed:
        limit(weak, "Your saved answer and your profile or other saved answers disagree")

    score = round(max(0.0, min(score, cap)), 2)
    level: Level = "high" if score >= limits.high else "medium" if score >= limits.medium else "low"
    if ev.sensitive:
        return Confidence(level, score, [] if level == "high" else [SENSITIVE_REASON])
    return Confidence(level, score, (doubts + why) if level != "high" else why)


_PLAIN = frozenset("""a an and are as at be been one by can did do does for from had has have i in is it me my of on or our
so that the this to was we were will with would you your yes no not s t am degree university college agree accept
acknowledge consent understand confirm""".split())


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower())) - _PLAIN


def says_more(answer: Iterable[str], option: str, question: str, education: bool) -> bool:
    """Whether an option that contains the answer also claims something the answer does not: "Yes, I already live in
    Denver" for a plain yes, or, for a school, degree or major, any added word (it names a different programme)."""
    answers = [a for a in answer if a]
    mine = _words(option)
    if any(a.strip().lower() in {"yes", "no"} for a in answers):
        new = mine - _words(question)
        return bool(mine) and len(new) / len(mine) > 0.5
    return education and bool(mine - _words(" ".join(answers)))


_CLAIMS = re.compile(r"\b(already|currently)\b|\b(live|reside|local|based)\b|\b(do not|don'?t) (need|require)\b|\bi have\b|"
                     r"\bwithout (assistance|relocat\w+|housing)", re.I)
_OTHER_PROGRAMME = {"technology", "technician", "pre", "minor", "education", "management", "associate"}


def overstates(answer: Iterable[str], option: str, question: str, major: bool) -> bool:
    """Of the options that say more than the answer (says_more), the ones that would be untrue to pick: a yes that also
    states where you live or what you do not need, and a major that is another programme ("Engineering Technology")."""
    answers = [a for a in answer if a]
    if any(a.strip().lower() in {"yes", "no"} for a in answers):
        return any(m.group(0).lower() not in question.lower() for m in _CLAIMS.finditer(option))
    return major and bool((_words(option) - _words(" ".join(answers))) & _OTHER_PROGRAMME)


def fingerprint(answer: str, against: Iterable[str]) -> str:
    """Marks a saved answer as settled by the person: this answer, against these contradicting answers. Editing the
    answer, or a contradicting source changing, gives another fingerprint, so the old confirmation stops counting."""
    parts = [" ".join(answer.lower().split()), *sorted({" ".join(a.lower().split()) for a in against})]
    return "confirmed:" + hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:24]

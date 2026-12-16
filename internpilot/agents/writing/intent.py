"""Step 1-2 of the writing pipeline: what a written question asks for, and the limits it states.

Deterministic. The result decides three things: whether a written answer may be generated at all (some questions
belong to the person: undocumented personal stories, attestations, sensitive disclosures, employer AI rules), how
accomplishments are weighted for it, and the format the answer must respect.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Kinds of written question. Order matters: the first match wins, so narrower kinds come first.
_KINDS: list[tuple[str, re.Pattern[str]]] = [(k, re.compile(p, re.I)) for k, p in [
    # Undocumented personal stories: only the person knows these (unless they already wrote one down).
    ("personal_story", r"\b(fail(ed|ure|ing)?|mistake|conflict|disagree(ment|d)?|weakness(es)?|setback|"
                       r"criticism|feedback you received|difficult (person|coworker|teammate|situation)|"
                       r"overc[oa]me (adversity|a personal)|ethical dilemma|time you (were wrong|changed your mind))\b"),
    # A technical test, not a question about the candidate: writing it for them misrepresents their ability.
    ("employer_test", r"\b(how would you (design|implement|build|solve|approach|debug)|design a system|"
                      r"write (a |an )?(function|program|algorithm|query)|solve the following|"
                      r"what is the (output|time complexity)|explain the difference between)\b"),
    ("not_on_resume", r"not (on|in|listed on|included (on|in)) your (resume|cv)|isn'?t on your (resume|cv)"),
    ("bullets_ability", r"\bbullet(s| points?)\b.{0,60}\b(ability|abilit|achievement|accomplishment|impact|skills?)"),
    ("leadership", r"\b(leadership|led (a|an|the) (team|group|project)|took (the )?initiative|"
                   r"time you led|lead(ing)? others|mentor(ed|ing)?)\b"),
    ("teamwork", r"\b(teamwork|team ?mates?|collaborat\w*|work(ed|ing)? (with|in|on) a team|cross-functional)\b"),
    ("ai_experience", r"\b(experience|work(ed)?|familiarity) (with|using|in|on) (ai|artificial intelligence|"
                      r"machine learning|ml|llms?|large language models?|generative ai|agents?)\b|"
                      r"\b(ai|llm|machine learning) (experience|projects?)\b"),
    ("skill_experience", r"\b(describe|tell us about|explain|share|walk us through) (your |any )?(\w+ ){0,2}"
                         r"(experience|background|work|familiarity|projects?) (with|in|using|involving)\b"),
    ("technical_challenge", r"\b(hardest|toughest|most (difficult|challenging|complex)|challenging|difficult) "
                            r"(technical |engineering )?(challenge|problem|project|bug|issue)|technical challenge|"
                            r"engineering challenge|challenging (engineering|technical) project"),
    ("accomplishment", r"\b(accomplishment|achievement|most (exceptional|impressive|proud)|proud(est)? of|"
                       r"exceptional (ability|work|technical)|impressive thing|something you (built|created|made)|"
                       r"project you('| a)re (most )?proud|best work|significant (project|contribution)|"
                       r"tell us about a (technical )?project|describe a (technical )?project)\b"),
    ("differentiation", r"\b(differentiat\w*|set(s)? you apart|stand out|unique(ly)? (qualif|skill|about)|"
                        r"what makes you (different|unique)|other (applicants|candidates))\b"),
    ("strengths", r"\b(strong (candidate|fit)|why should we (hire|choose|pick)|good fit|great fit|qualif(y|ies|ied) "
                  r"you|what (would|will|can) you bring|your (greatest |biggest )?strengths?|best candidate)\b"),
    ("alternative", r"(didn'?t|did not|doesn'?t|does not) exist|if not (here|us)|other than (us|this)"),
    ("goals", r"\b(want to (get|gain|learn) (out of|from)|hope to (gain|learn|get|achieve)|goals?|"
              r"where do you see yourself|career (plans?|aspirations?)|after (graduation|this internship)|"
              r"what do you (want|hope) to (learn|achieve|accomplish))\b"),
    ("why_role", r"\bwhy (are you|you'?re) (interested|applying) (in|for) (this|the) (role|position|internship|"
                 r"program|team)|why (this|the) (role|position|internship|team)|interest(s|ed)? you about "
                 r"(this|the) (role|position|internship)|what (interests|excites|attracts) you about (this|the) "
                 r"(role|position|internship|team|program)"),
    ("why_company", r"\bwhy\b.{0,60}\b(join|work (at|for|with)|apply|us|company|here|interested)|what (interests|"
                    r"excites|attracts|draws) you|excites you about|why (do|did) you (want|apply)|"
                    r"motivat\w+ (you )?to (apply|join)|interest(ed)? in (joining|working)"),
    ("about_you", r"\b(about yourself|introduce yourself|who you are|your background)\b"),
    ("hobbies", r"\b(hobb(y|ies)|activities you enjoy|outside (of )?(work|school|class)|for fun|free time|"
                r"things you enjoy)\b"),
    ("cover_letter", r"\bcover letter\b"),
    ("additional", r"\b(anything else|additional (information|comments)|is there anything)\b"),
]]

PERSON_ONLY = {"personal_story": "this asks about a personal experience that is not in your verified profile",
               "employer_test": "this is the employer's own technical test; answering it for you would misrepresent "
                                "your ability"}

# Question type -> weights over Accomplishment.scores (see candidate.DIMENSIONS).
WEIGHTS: dict[str, dict[str, float]] = {
    "default": dict(relevance=20, sophistication=10, complexity=10, impact=15, ownership=10, scale=5,
                    company_fit=10, distinctiveness=5, question_fit=10, evidence=5),
    "technical_challenge": dict(relevance=12, sophistication=15, complexity=25, impact=15, ownership=8, scale=5,
                                company_fit=5, distinctiveness=5, question_fit=5, evidence=5),
    "accomplishment": dict(relevance=12, sophistication=13, complexity=15, impact=22, ownership=10, scale=8,
                           company_fit=5, distinctiveness=7, question_fit=3, evidence=5),
    "bullets_ability": dict(relevance=12, sophistication=13, complexity=13, impact=22, ownership=10, scale=8,
                            company_fit=7, distinctiveness=7, question_fit=3, evidence=5),
    "leadership": dict(relevance=8, sophistication=4, complexity=5, impact=12, ownership=35, scale=10,
                       company_fit=4, distinctiveness=5, question_fit=12, evidence=5),
    "teamwork": dict(relevance=8, sophistication=4, complexity=6, impact=10, ownership=12, scale=10,
                     company_fit=5, distinctiveness=5, question_fit=35, evidence=5),
    "ai_experience": dict(relevance=10, sophistication=15, complexity=12, impact=13, ownership=8, scale=5,
                          company_fit=7, distinctiveness=5, question_fit=20, evidence=5),
    "skill_experience": dict(relevance=10, sophistication=12, complexity=10, impact=12, ownership=8, scale=5,
                             company_fit=8, distinctiveness=5, question_fit=25, evidence=5),
    "why_company": dict(relevance=20, sophistication=8, complexity=7, impact=12, ownership=8, scale=5,
                        company_fit=25, distinctiveness=5, question_fit=5, evidence=5),
    "why_role": dict(relevance=28, sophistication=8, complexity=8, impact=12, ownership=8, scale=4,
                     company_fit=17, distinctiveness=5, question_fit=5, evidence=5),
    "strengths": dict(relevance=22, sophistication=12, complexity=10, impact=18, ownership=10, scale=5,
                      company_fit=10, distinctiveness=5, question_fit=3, evidence=5),
    "differentiation": dict(relevance=14, sophistication=12, complexity=10, impact=14, ownership=10, scale=5,
                            company_fit=5, distinctiveness=25, question_fit=0, evidence=5),
    "goals": dict(relevance=25, sophistication=8, complexity=7, impact=10, ownership=8, scale=4,
                  company_fit=20, distinctiveness=5, question_fit=8, evidence=5),
}
WEIGHTS["alternative"] = WEIGHTS["goals"]
WEIGHTS["not_on_resume"] = WEIGHTS["accomplishment"]
WEIGHTS["about_you"] = WEIGHTS["strengths"]
WEIGHTS["cover_letter"] = WEIGHTS["why_role"]

_NUM_WORD = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "a few": 2, "a couple": 2, "couple": 2}


@dataclass(frozen=True)
class Limits:
    words: int
    chars: int | None
    sentences: int | None = None   # "in 3-4 sentences" -> 4
    bullets: bool = False
    count: int = 1                 # examples or bullets asked for


@dataclass(frozen=True)
class Intent:
    kind: str
    limits: Limits
    person: str | None = None        # why only the person can answer this, when that is the case
    facets: tuple[str, ...] = field(default_factory=tuple)   # extra asks inside the question ("and why", "and how")

    @property
    def weights(self) -> dict[str, float]:
        return WEIGHTS.get(self.kind, WEIGHTS["default"])

    @property
    def motivation(self) -> bool:
        return self.kind in {"why_company", "why_role", "goals", "alternative", "cover_letter"}


def classify(question: str) -> str:
    q = " ".join((question or "").split())
    for kind, rx in _KINDS:
        if rx.search(q):
            return kind
    return "other"


def limits(question: str, maxlength: int | None = None, default_words: int = 150) -> Limits:
    """Word, character, sentence and bullet limits the question or the field states. Never loosened later."""
    q = " ".join((question or "").split())
    words = default_words
    if m := re.search(r"(\d{2,4})\s*(?:-|to|–)?\s*(?:\d{2,4}\s*)?(?:words?|-word)", q, re.I):
        nums = [int(n) for n in re.findall(r"\d{2,4}", m.group(0))]
        words = max(nums)
        # "Approx. 200 words" and "about 200 words": a little under is safer than over.
        if re.search(r"(approx|about|around|roughly|~)\W*\s*" + re.escape(m.group(0)[:4]), q, re.I):
            words = int(words * 1.05)
    chars = maxlength
    if m := re.search(r"(\d{2,5})\s*(?:characters?|chars?)", q, re.I):
        chars = min(int(m.group(1)), chars or 10**6)
    sentences = None
    if m := re.search(r"(?:in |no more than |up to |at most |max(?:imum)? (?:of )?)?(?:(\d|one|two|three|four|five|a few|a couple|couple)"
                      r"(?:\s*(?:-|to|–|or)\s*(\d|one|two|three|four|five))?) sentences", q, re.I):
        top = (m.group(2) or m.group(1)).lower()
        sentences = int(top) if top.isdigit() else _NUM_WORD.get(top, 3)
        words = min(words, 30 * sentences)
    bullets = bool(re.search(r"\bbullet", q, re.I))
    count = 1
    if m := re.search(r"\b(\d|one|two|three|four|five)(?:\s*(?:-|–|to|or)\s*(\d|one|two|three|four|five))? "
                      r"(?:\w+ ){0,2}(?:examples?|bullets?|bullet points|accomplishments?|projects?|things|reasons?)\b",
                      q, re.I):
        lo = m.group(1).lower()
        count = int(lo) if lo.isdigit() else _NUM_WORD.get(lo, 1)
        if m.group(2) and bullets:
            count = min(3, max(count, int(m.group(2)) if m.group(2).isdigit() else _NUM_WORD.get(m.group(2).lower(), count)))
    elif bullets:
        count = 2
    return Limits(words=max(20, words), chars=chars, sentences=sentences, bullets=bullets, count=max(1, min(count, 5)))


def read(question: str, maxlength: int | None = None, default_words: int = 150) -> Intent:
    kind = classify(question)
    facets = tuple(f for f, rx in (("why", r"\bwhy\b"), ("how", r"\bhow\b"), ("what_learned", r"\blearn(ed)?\b"),
                                   ("differently", r"\bdifferently\b"), ("impact", r"\bimpact\b"))
                   if re.search(rx, question or "", re.I))
    return Intent(kind, limits(question, maxlength, default_words), PERSON_ONLY.get(kind), facets)

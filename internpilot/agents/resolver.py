"""Question resolution: how one application form field gets answered.

Hierarchy (first hit wins; every step is truthful by construction or validated afterwards):

1. **Verified memory, exact** - an answer you gave before to this question (``kb_answers``), honoring its scope:
   ``general`` answers apply to every employer, ``company:<name>`` answers only to that employer.
2. **Verified memory, semantic** - the same question worded differently, matched by embedding similarity *within
   the same question category* (a salary answer never answers a relocation question).
3. **Profile rules** - deterministic answers from the structured profile (name, school, sponsorship...). A rule's
   answer must be *plausible* for the field: a yes/no question gets yes/no, a year field gets a year, a choice
   field gets one of its options. Keyword collisions ("Will you be returning to school?" -> the school's name)
   fail this check and fall through instead of being typed in.
4. **Academic rules** - GPA questions, kept separate per institution (see ``academic``).
5. **Retrieval** - skill/experience yes-no questions answered from the resume's skills and project bullets.
6. **LLM reasoning** - the question, field type, options, nearby labels, employer, posting excerpt, the sourced
   candidate facts and relevant verified answers go to the model, which returns an answer plus the ids of the
   facts it relied on. Written answers go to the response agent instead.
7. **Validation** - choices must be real options, cited facts must exist, numbers must appear in the cited
   facts, and protected claims (clearances, certifications, willingness you never stated) are refused.
8. **The person** - only when nothing above produced a truthful answer, and only for required fields.

Some categories never go to the model at all: compensation, relatives at the employer, legal agreements, privacy
acknowledgements, background checks and offer deadlines are answered from verified memory or by you. Answers to
them are remembered (with the scope their category allows) so each is asked once.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field

from ..db import Database, qkey
from ..embeddings import cosine, embed
from ..llm import CachedPrompt, LLMUnavailable
from ..models import Job, norm_company
from ..rag.compress import relevant_excerpt
from ..security import sanitize_untrusted, validate_generated_answer, wrap_untrusted
from .confidence import fingerprint
from .profile import ALL_US_LOCATIONS, DECLINE, NO, YES, Answer, ProfileAgent, age_asked, choose_option, match_option

# ------------------------------------------------------------------ categories and their reuse policy

CATEGORY_RULES: list[tuple[str, re.Pattern[str]]] = [(c, re.compile(p, re.I)) for c, p in [
    ("gpa", r"\bgpa\b|grade point"),
    ("compensation", r"salary|compensation|pay (expectation|range|rate)|desired (pay|rate|wage)|hourly rate|"
                     r"expected (pay|wage|rate)|\bwage"),
    ("legal_attestation", r"arbitration|non-?compete|non-?solicit|electronic signature|\bsignature\b|"
                          r"i (hereby )?(certify|attest|affirm)|accurate (and|&) complete|truthful"),
    ("privacy_ack", r"privacy (notice|policy|statement)|\bgdpr\b|data (protection|privacy)|personal data|"
                    r"confidentiality acknowledg|consent to (the )?(processing|collection)|applicant data"),
    ("employer_disclosure", r"conflicts? of interest|history with |(?:client|partner).{0,40}competitor"),
    ("relatives", r"relatives?|family members?|related to (anyone|an employee|a current)|spouse"),
    # Criminal history is its own category: consent to a background check must never answer it.
    ("criminal", r"criminal|convicted|conviction|felony|misdemeanor|pleaded (guilty|no contest)"),
    ("background", r"background (check|screen|investigation)|drug (test|screen)"),
    ("offers", r"offer deadlines?|competing offers?|other offers?|pending offers?|deadline.{0,30}offer"),
    ("referral", r"\breferr(ed|al)\b|who referred"),
    ("work_auth", r"sponsor|\bvisa\b|authori[sz]ed to work|work authori[sz]ation|citizen|immigration|"
                  r"u\.?s\.? person|export control|\bitar\b|\bear\b|green card|permanent resident|embargoed"),
    ("clearance", r"clearance|polygraph|security\+|secret\b"),
    ("credentials", r"certification|certificate|licen[cs]e"),
    ("languages", r"(?<!programming )(?<!coding )(?<!scripting )(?<!software )\blanguages?\b|fluent|proficien\w* in (english|spanish|french|german|mandarin)"),
    ("marketing", r"newsletter|marketing (emails?|communications)|\bsms\b|text messages?|talent community|"
                  r"receive (updates|news|emails)|job alerts"),
    ("accommodation", r"\baccommodations?\b(?!.{0,30}(housing|relocation))"),
    ("eeo", r"gender|\brace\b|ethnicity|hispanic|latin[oxa]|veteran|disabilit|pronouns?|sexual orientation|"
            r"lgbt|transgender"),
    ("education", r"school|universit|college|degree|\bmajor\b|discipline|field of study|area of study|"
                  r"graduat|enrolled|\bstudent\b|program type|class standing|year in school|academic|"
                  r"semester|quarter|coursework|\bsat\b|\bact\b"),
    ("availability", r"\bstart\b|availab|duration|co-?op|full[- ]time|part[- ]time|\bmonths?\b|summer|spring|"
                     r"\bfall\b|winter|hours per week|\bweeks?\b|immediately|which (internship|term|position)"),
    ("location", r"relocat|on-?site|in[- ]person|\boffice|location|commute|hybrid|remote|\bbased in\b|"
                 r"work (out of|from)"),
    ("motivation", r"in your own words|\bwhy\b|interest(ed|s)? (you|in)|excit|motivat|goals?|want to get out|what (kind|type) of "
                   r"(company|work)|didn'?t exist|passion"),
    ("personal", r"fail(ed|ure)|proud|not on your resume|activities|hobbies|about yourself|outside of (work|school)|"
                 r"exceptional|accomplish|challenge|working (with|on|in) a team|teamwork|strong candidate"),
    ("employment_history", r"employed|employer|worked (for|at)|work(ing)? (for|at)|history with|former|"
                           r"current (company|role|title|position)|\bcompany\b"),
    ("contact", r"\bname\b|e-?mail|phone|address|\bcity\b|\bstate\b|\bzip\b|postal|country|linkedin|github|"
                r"website|portfolio|\burl\b"),
    ("heard_about", r"hear about|heard about|how did you (find|learn)|where did you (first )?(hear|find|see)"),
    ("skills", r"experience (with|in|using)|proficien|familiar|exposure to|knowledge of|worked with|programming"),
]]

# Categories whose answers apply to any employer vs. only to the employer that asked.
COMPANY_SCOPED = {"employer_disclosure", "legal_attestation", "privacy_ack", "motivation", "location", "referral", "heard_about"}
# Categories that are effectively one question however they are worded: any verified answer in the category is
# the answer (subject to options fitting). Others need a close semantic match.
SINGLE_TOPIC = {"compensation", "relatives", "background", "offers", "languages", "marketing"}
# Never answered by the model: verified memory or the person.
NEVER_LLM = {"employer_disclosure", "compensation", "relatives", "legal_attestation", "privacy_ack", "background", "criminal", "offers",
             "referral", "accommodation", "eeo"}
# Work-authorization facts reach the model only for these questions, and only after the local rules failed.
SENSITIVE_LLM = {"work_auth", "clearance"}
# Confidence (decision 082): reasons on these are one fixed sentence, and nothing about the answer is recorded.
PERSONAL = NEVER_LLM | SENSITIVE_LLM
CHECK = "check"   # pending_questions.reason: InternPilot has an answer and wants the person to confirm it
# A saved answer may differ from the profile on purpose here (a preferred name, how you heard about one employer).
OWN_WORDING = {"contact", "heard_about", "motivation", "personal"}
# Verified answers that go stale.
EXPIRES_DAYS = {"offers": 30}


def categorize(label: str) -> str:
    for cat, rx in CATEGORY_RULES:
        if rx.search(label or ""):
            return cat
    return "other"


# Details that make two similar-looking questions different ones: a number (15% / 75% travel, 10 / 38 weeks), the
# season, the shift, or asking about the past ("ever failed a drug test") rather than consent to one.
_DETAILS = {"season": r"spring|summer|fall|autumn|winter", "shift": r"\b(?:day|night|evening|morning|overnight|swing)s?\b(?= ?shifts?)",
            "days": r"weekends?|weekdays?", "rate": r"hour(?:ly)?|annual(?:ly)?|year(?:ly)?|month(?:ly)?|week(?:ly)?"}
_PAST = re.compile(r"\b(ever|fail(ed)?|disqualif\w*|refused|previous(ly)?|did you|last job|have you (been|had|taken))\b", re.I)
_ABOUT = re.compile(r"government|official|politic|federal|military|competitor|vendor|supplier|client", re.I)


def same_details(category: str, a: str, b: str) -> bool:
    """Whether a saved answer to `b` can answer `a`, beyond the two sharing a topic. Only what both state is compared,
    so leaving a detail out is not a difference; asking about the past is always different from asking for consent."""
    a, b = a.lower(), b.lower()
    na, nb = _numbers(a), _numbers(b)
    if na and nb and na != nb:
        return False
    for name, rx in _DETAILS.items():
        if name == "rate" and category != "compensation":
            continue
        fa = {re.sub(r"(ly|s)$", "", m).replace("annual", "year").replace("autumn", "fall") for m in re.findall(rx, a)}
        fb = {re.sub(r"(ly|s)$", "", m).replace("annual", "year").replace("autumn", "fall") for m in re.findall(rx, b)}
        if fa and fb and fa.isdisjoint(fb):
            return False
    if category in {"background", "compensation"} and bool(_PAST.search(a)) != bool(_PAST.search(b)):
        return False
    if category == "relatives" and set(_ABOUT.findall(a)) != set(_ABOUT.findall(b)):
        return False
    return not (category == "languages" and bool(re.search(r"how (many|long)|years", a)) != bool(
        re.search(r"how (many|long)|years", b)))


def scope_for(category: str, company: str, answer: str = "", question: str = "") -> str:
    """Where a verified answer may be reused. A "No" about relatives or referrals holds for every employer;
    a "Yes" names someone at one employer, so it stays with that employer. A question that names the employer
    is about that employer."""
    nc = norm_company(company) if company else ""
    if TODAY_DATE_Q.search(question):
        return f"company:{nc}"
    if category in {"relatives", "referral"}:
        # Decided by the answer, even when the question names the employer ("relatives employed by X?"). With no
        # answer yet (grouping open questions) assume the general case; a "Yes" is re-scoped when it is saved.
        if answer and not re.match(r"\s*(no|none|n/a)\b", answer, re.I):
            return f"company:{nc}"
        return "general"
    if nc and len(nc) >= 3 and nc in norm_company(question):
        return f"company:{nc}"
    if category in COMPANY_SCOPED:
        return f"company:{nc}"
    return "general"


# ------------------------------------------------------------------ field description

CHOICE_KINDS = {"select", "radio", "buttons", "checkbox_group", "combobox"}
TEXT_KINDS = {"text", "textarea", "email", "url", "tel", "input", "number"}
YESNO_Q = re.compile(r"^\W*(and |or )?(are|is|do|does|did|will|would|can|could|have|has|were|was|should|may|am)\b",
                     re.I)
NA_OPTION = re.compile(r"\bn/?a\b|not applicable|not (yet )?(established|available|calculated)|no gpa|"
                       r"(do not|don'?t|does not) have (a|an)? ?gpa|\bnone\b|first (semester|term|year)|"
                       r"not (yet )?received|no grades", re.I)


@dataclass
class Question:
    label: str
    kind: str
    options: list[str] = field(default_factory=list)
    required: bool = False
    section: str = ""
    context: list[str] = field(default_factory=list)   # labels of nearby fields, in page order
    maxlength: int | None = None

    @property
    def clean(self) -> str:
        return " ".join((self.label or "").replace("✱", " ").replace("*", " ").split())

    @property
    def category(self) -> str:
        return categorize(self.clean)

    def asks_yes_no(self) -> bool:
        sentences = [s.strip() for s in re.findall(r"[^?.!]*\?", self.clean)] or [self.clean]
        return bool(YESNO_Q.search(sentences[-1]))

# The question is somewhere else on the page. The scan adds that text when it finds it (forms.withAbove).
POINTS_AWAY = re.compile(r"\b(belong to|any|one|which|either|each|all) of the [\w\s]{0,40}\b(above|below)\b|"
                         r"\b(categories|statements|criteria|conditions|items) (listed |described )?(above|below)\b", re.I)


def unseen_question(q: Question) -> bool:
    """The label only points at text the scan did not find."""
    return q.kind != "checkbox" and len(q.clean) < 200 and bool(POINTS_AWAY.search(q.clean))


def bare_heading(q: Question) -> bool:
    """"Application Questions" over a Yes and a No: what was asked is not in the label."""
    return (any(re.match(r"\W*(yes|no)\W*$", o, re.I) for o in q.options) and not q.asks_yes_no()
            and "?" not in q.clean and len(q.clean.split()) <= 3)


@dataclass
class Resolution:
    answer: Answer | None
    stage: str                    # memory | profile | rag | llm | blank | human
    reason: str | None = None     # pending reason when stage == "human"
    note: str = ""


def _real_options(options: list[str]) -> list[str]:
    return [o for o in options if o and o.strip() and not re.match(r"(?i)^(select|choose|--|please select)", o.strip())]


def _yes_no_like(ans: Answer) -> bool:
    vals = [ans.value] if isinstance(ans.value, str) else list(ans.value)
    return all(re.match(r"\s*(yes|no|true|false|y|n)\b", str(v), re.I) for v in vals) and bool(vals)


_NUM = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])")


def _numbers(text: str) -> set[float]:
    out = set()
    for m in _NUM.findall(text or ""):
        try:
            out.add(round(float(m), 2))
        except ValueError:
            pass
    return out


def numbers_grounded(answer: str, *sources: str) -> bool:
    """Every number in a generated answer must appear in the facts (or the question/posting it answers)."""
    allowed: set[float] = set()
    for s in sources:
        allowed |= _numbers(s)
    return all(n in allowed for n in _numbers(answer))


# ------------------------------------------------------------------ LLM output

class Resolved(BaseModel):
    decision: Literal["answer", "leave_blank", "needs_human"]
    answer: str = Field("", description="The answer text, or the exact option text for a single-choice field")
    selections: list[str] = Field(default_factory=list, description="Exact option texts for a multi-select field")
    fact_ids: list[str] = Field(default_factory=list, description="Ids like F3 or V2 of the facts relied on")
    why: str = Field("", description="One short sentence explaining the inference")


DATED_PART = re.compile(r"\b(start|end|from|to) date\b.{0,10}\b(month|year)\b|^\W*(start|end) (month|year)\b", re.I)
# Working through a stated late-summer end date ("June 1st to August 31st", "through September 1").
END_DATE_Q = re.compile(r"(entire|full) (duration|length|summer)|(through|until|to|-|–)\s*(late )?(august|aug|september|sept?)\b",
                        re.I)
PROTECTED_HOLD = re.compile(r"\b(hold|have|possess|obtained|earned|currently)\b[^?]{0,60}\b(clearance|certificat\w*|"
                            r"licen[cs]e)", re.I)
WILLING_CLEARANCE = re.compile(r"(obtain|eligible for|able to get|willing to (get|undergo|apply)).{0,40}clearance", re.I)
# A field that takes the day it is filled in ("Date", "Today's date", "Date signed"): never answered from memory.
TODAY_DATE_Q = re.compile(r"^\W*((today'?s|current|signature|signed) date|date( signed| of signature)?|"
                          r"date \(mm/dd/yyyy\))\W*(\(required\))?\W*$", re.I)
# When the applicant can start: a month in the past is out of date, whatever the source.
START_DATE_Q = re.compile(r"\b(earliest|available|availability|start(ing)? date|when can you (start|begin)|"
                          r"date you (can|could) start)\b", re.I)
# Start dates of past entries (a job held, a school attended) are rightly in the past.
PAST_ENTRY = re.compile(r"employ|employer|work (history|experience)|position held|school|degree|educat|attend|"
                        r"graduat|enrol", re.I)
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"], start=1)}


def _parse_date(value: str) -> tuple[int, int, int | None] | None:
    """(year, month, day or None) from '2026-12-10', '12/10/2026', 'December 10, 2026', 'May 2025', '05/2025'."""
    v = value.strip().lower()
    if m := re.fullmatch(r"(\d{4})-(\d{1,2})(?:-(\d{1,2}))?", v):
        return int(m[1]), int(m[2]), int(m[3]) if m[3] else None
    if m := re.fullmatch(r"(\d{1,2})/(?:(\d{1,2})/)?(\d{4})", v):
        return int(m[3]), int(m[1]), int(m[2]) if m[2] else None
    if m := re.fullmatch(r"([a-z]{3})[a-z]*\.?\s+(?:(\d{1,2})(?:st|nd|rd|th)?,?\s+)?(\d{4})", v):
        if m[1] in _MONTHS:
            return int(m[3]), _MONTHS[m[1]], int(m[2]) if m[2] else None
    return None


def stale_date(label: str, value: object, today: date | None = None) -> str | None:
    """Why a date answer is out of date, or None: a today's-date field holding another day, or a start/availability
    date in a month that has passed. Text that is not a date is left alone."""
    if not isinstance(value, str) or not (got := _parse_date(value)):
        return None
    t = today or date.today()
    y, mo, d = got
    if TODAY_DATE_Q.search(label):
        if d is None or abs((date(y, mo, d) - t).days) > 1:
            return f"'{label[:60]}' should be today's date, not {value}"
    elif START_DATE_Q.search(label) and not PAST_ENTRY.search(label) and (y, mo) < (t.year, t.month):
        return f"'{label[:60]}' is a start date in the past ({value})"
    return None


def verified_memory(profile: ProfileAgent, db: Database | None) -> list[dict]:
    rows = [dict(r) for r in db.kb_all(usable_only=True)] if db else []  # switched off or expired: never used
    for e in profile.p.answers:  # answers kept in profile.yaml are verified and general
        rows.append({"qkey": qkey(e.q), "question": e.q, "answer": e.a, "source": "profile", "category": None,
                     "scope": "general", "reusable": 1, "verified_at": None})
    now = datetime.now(timezone.utc)
    out = []
    for r in rows:
        # The question text came from an employer's form. One that reads like instructions is never reused and
        # never shown to the model as a verified answer (memory poisoning).
        if sanitize_untrusted(r["question"] or "", 2000)[1]:
            continue
        # Answers saved before categories existed only match their exact question: some name an employer.
        r["legacy"] = not r.get("category")
        r["category"] = r.get("category") or categorize(r["question"])
        r["scope"] = r.get("scope") or "general"
        days = EXPIRES_DAYS.get(r["category"])
        if days and r.get("verified_at"):
            try:
                if datetime.fromisoformat(r["verified_at"]) < now - timedelta(days=days):
                    continue
            except ValueError:
                pass
        out.append(r)
    return out


def _contradict(a: str, b: Answer, options: list[str]) -> bool:
    """Whether two answers to the same question cannot both be true. Only clear cases count: they pick different
    options, one says yes and the other no, or they are different numbers. Differently worded text does not."""
    if b.value in ("", None, []) or b.value == ALL_US_LOCATIONS or not isinstance(b.value, str):
        return False
    if _yes_no_like(Answer(a, "kb")) and _yes_no_like(b) and a.strip().lower()[:1] != b.value.strip().lower()[:1]:
        return True
    if options:
        ma, mb = match_option(options, Answer(a, "kb")), match_option(options, b)
        return bool(ma and mb and ma[0] != mb[0] and "similar" not in (ma[1], mb[1]))
    num = r"\s*-?\d+(\.\d+)?\s*"
    return bool(re.fullmatch(num, a) and re.fullmatch(num, b.value)) and float(a) != float(b.value)


def _stated(value: str, texts: list[str]) -> bool:
    """The answer's own words appear in one cited fact, and that fact is neither inferred nor negative. A bare yes or
    no is always a conclusion."""
    words = re.findall(r"[a-z0-9.+#]+", value.lower())
    if not words or words[0] in {"yes", "no", "true", "false", "none", "n"}:
        return False
    return any(set(words) <= set(re.findall(r"[a-z0-9.+#]+", t.lower())) for t in texts
               if not re.search(r"\(inferred|\b(no|not|never|none|without)\b", t, re.I))


class QuestionResolver:
    """Shared by every application worker (one per process); holds no per-application state."""

    def __init__(self, profile: ProfileAgent, responses, db: Database, llm=None, embedder=None):
        self.pa = profile
        self.ra = responses
        self.db = db
        self.llm = llm
        self.embedder = embedder
        self._vecs: dict[str, object] = {}

    # ------------------------------------------------------------ embeddings
    def _vec(self, text: str):
        v = self._vecs.get(text)
        if v is None:
            try:
                v = self.embedder.embed(text) if self.embedder is not None else embed(text)
            except Exception:  # noqa: BLE001 - model missing or failing: lexical similarity still works
                self.embedder = None
                v = embed(text)
            if len(self._vecs) > 5000:
                self._vecs.clear()
            self._vecs[text] = v
        return v

    @property
    def _semantic(self) -> bool:
        return self.embedder is not None and not str(getattr(self.embedder, "name", "")).startswith("hashing")

    def similarity(self, a: str, b: str) -> float:
        return cosine(self._vec(a), self._vec(b))

    # ------------------------------------------------------------ 1-2. verified memory
    def _memory_rows(self) -> list[dict]:
        return verified_memory(self.pa, self.db)

    def _fits(self, q: Question, value: str) -> bool:
        opts = _real_options(q.options)
        return not opts or choose_option(opts, Answer(value, "kb")) is not None

    def memory(self, q: Question, company: str, specific_first: bool = False) -> tuple[Answer, dict] | None:
        """The saved answer to this question. `answer.basis` says how closely it matched (agents/confidence.py).
        `specific_first`: an answer saved for this employer wins over a general one to the same question."""
        rows = self._memory_rows()
        if not rows:
            return None
        if TODAY_DATE_Q.search(q.clean):
            # An explicit date the person just entered can complete the same employer's form today.
            # Old dates and dates from unrelated applications must never fill a new signature.
            for row in rows:
                if (company and row["scope"] == f"company:{norm_company(company)}"
                        and qkey(row["question"]) == qkey(q.clean)
                        and _parse_date(row["answer"]) == date.today().timetuple()[:3]):
                    return Answer(row["answer"], "kb", basis={"source": "saved_exact", "row": row}), row
            return None
        key = qkey(q.clean)
        usable = self._usable(q, company, rows)
        if specific_first:
            usable.sort(key=lambda r: r["scope"] == "general")
        for r in usable:  # exact
            if qkey(r["question"]) == key and self._fits(q, r["answer"]):
                return Answer(r["answer"], "kb", basis={"source": "saved_exact", "row": r}), r
        cat = q.category
        if cat in {"other", "contact", "eeo", "employer_disclosure", "legal_attestation", "privacy_ack"} or re.match(r"(education|employment): ", q.clean, re.I):
            return None  # too varied to match loosely (or one history block's entry): exact matches only
        best, best_s = None, -1.0
        close: list[tuple[float, str]] = []
        for r in usable:
            if r["category"] != cat or r["legacy"]:
                continue
            # A yes/no question takes only a yes/no answer and the other way round ("English" never answers
            # "Are you fluent in Spanish?").
            if q.asks_yes_no() != _yes_no_like(Answer(r["answer"], "kb")) or not same_details(cat, q.clean, r["question"]):
                continue
            s = self.similarity(q.clean, r["question"])
            fits = self._fits(q, r["answer"])
            if fits:
                close.append((s, r["answer"]))
            if s > best_s and fits:
                best, best_s = r, s
        if best is None:
            return None
        # One-topic categories hold a single standing answer, so the category match carries the decision; word
        # hashing cannot see that "compensation" and "salary" mean the same thing, so it adds no threshold there.
        threshold = (0.55 if self._semantic else 0.0) if cat in SINGLE_TOPIC else (0.90 if self._semantic else 0.80)
        if best_s < threshold:
            return None
        other = [s for s, a in close if self._differs(q, best["answer"], a)]
        return Answer(best["answer"], "kb", basis={
            "source": "saved_loose", "row": best, "similarity": round(best_s, 4), "semantic": self._semantic,
            "one_topic": cat in SINGLE_TOPIC, "reworded": self._reworded(q.clean, best["question"]),
            "gap": round(best_s - max(other), 4) if other else None}), best

    def _usable(self, q: Question, company: str, rows: list[dict]) -> list[dict]:
        cscope = f"company:{norm_company(company)}" if company else ""
        usable = [r for r in rows if r["scope"] == "general" and r.get("reusable", 1) or r["scope"] == cscope]
        if q.category in {"employer_disclosure", "legal_attestation", "privacy_ack"}:
            usable = [r for r in usable if cscope and r["scope"] == cscope]
        return usable

    @staticmethod
    def _reworded(a: str, b: str) -> bool:
        wa, wb = set(qkey(a).split()), set(qkey(b).split())
        return bool(wa - wb and wb - wa)

    @staticmethod
    def _differs(q: Question, a: str, b: str) -> bool:
        opts = _real_options(q.options)
        if opts:
            return choose_option(opts, Answer(a, "kb")) != choose_option(opts, Answer(b, "kb"))
        if _yes_no_like(Answer(a, "kb")) and _yes_no_like(Answer(b, "kb")):
            return a.strip().lower()[:1] != b.strip().lower()[:1]
        return qkey(a) != qkey(b)

    def rivals(self, q: Question, value: str, company: str, scope: str = "general", key: str = "",
               section: str = "", source: str = "") -> list[str]:
        """What contradicts the saved answer `value` (stored under `key` for `scope`): other saved answers to exactly
        this question, and the profile's own answer. Only sources this question may already be answered from. An
        answer saved for one employer overrides a general one on purpose, so that pair is not a contradiction."""
        opts = _real_options(q.options)
        out = [r["answer"] for r in self._usable(q, company, self._memory_rows())
               if qkey(r["question"]) == qkey(q.clean) and not (r.get("qkey") == key and r["scope"] == scope)
               and not (scope != "general" and r["scope"] == "general")
               and _contradict(value, Answer(r["answer"], "kb"), opts)]
        if q.category == "employer_disclosure" or q.category in OWN_WORDING or q.kind == "textarea":
            return out
        label = re.sub(r"^(Education|Employment): ", "", q.label)
        section = section or (m.group(1).lower() if (m := re.match(r"(Education|Employment): ", q.label)) else "")
        said = self.pa.answer(label, q.kind, company, section=section, source=source, use_kb=False)
        if said is not None and self.plausible(q, said) and _contradict(value, said, opts):
            out.append(str(said.value))
        return out

    # ------------------------------------------------------------ 3. rule plausibility
    def plausible(self, q: Question, ans: Answer) -> bool:
        if ans.value in ("", None, []):
            return False
        if ans.value == ALL_US_LOCATIONS:
            return q.kind in CHOICE_KINDS
        opts = _real_options(q.options)
        if opts and q.kind in CHOICE_KINDS - {"checkbox_group"}:
            return choose_option(opts, ans) is not None
        if opts and q.kind == "checkbox_group" and _yes_no_like(ans) and choose_option(opts, ans) is None:
            return False     # "Are you able to work from our office?" over a list of offices wants an office
        v = ans.value if isinstance(ans.value, str) else " ".join(ans.value)
        if q.asks_yes_no() and not opts and not _yes_no_like(ans):
            # A dropdown whose options load only when opened ("Are you Hispanic/Latino?" on Greenhouse) may still
            # take a decline; the fill step picks it only if such an option exists, else leaves the field alone.
            return q.kind == "combobox" and v in DECLINE
        if q.kind == "number" and not re.fullmatch(r"\s*-?\d+(\.\d+)?\s*", v):
            return False
        if re.search(r"\byear\b\W*$", q.clean, re.I) and not re.search(r"\bmonth\b", q.clean, re.I) and not re.fullmatch(r"\s*(19|20)\d\d\s*", v):
            return False
        return True

    # ------------------------------------------------------------ 4. academic
    def academic(self, q: Question) -> Resolution | None:
        """GPA by institution. A previous school's GPA is reported only when the question asks for
        the previous school; a current GPA that does not exist yet is "not applicable", blank, or explained."""
        if q.category != "gpa":
            return None
        lab = q.clean.lower()
        edu = self.pa.p.education
        cur = self.pa.current_edu
        prev = [e for e in edu if e is not cur]
        if re.search(r"high ?school|secondary", lab):
            return None if q.required else Resolution(None, "blank", note="high-school GPA not on file")
        names = {e.school.lower(): e for e in edu}
        named = next((e for n, e in names.items() if n in lab or n.replace("university", "").strip() in lab), None)
        wants_prev = bool(re.search(r"previous|prior|former|transfer(red)? from|last (school|institution|"
                                    r"university)|undergraduate (institution )?before", lab))
        target = named or (prev[0] if wants_prev and prev else None)
        opts = _real_options(q.options)
        if target is not None and target is not cur:
            if not target.gpa:
                return None
            g = target.gpa
            return Resolution(Answer(g, "profile", [g, f"{float(g):.1f}", f"{float(g):.2f}"]), "profile",
                              note=f"GPA at {target.school}")
        if cur.gpa:  # a current GPA exists on the resume
            return Resolution(Answer(cur.gpa, "profile", [cur.gpa, f"{float(cur.gpa):.1f}"]), "profile")
        na = [o for o in opts if NA_OPTION.search(o)]
        if na:
            return Resolution(Answer(na[0], "profile"), "profile", note="no GPA established yet at the current school")
        if not q.required:
            return Resolution(None, "blank", note="no GPA established yet; optional field left blank")
        if q.kind in {"text", "input", "textarea"} and not opts:
            p = prev[0] if prev and prev[0].gpa else None
            text = (f"N/A - first semester at {cur.school} (transferred from {p.school}, GPA {p.gpa}/4.00)"
                    if p else f"N/A - no GPA established yet at {cur.school}")
            if q.maxlength and len(text) > q.maxlength:
                text = "N/A"
            return Resolution(Answer(text, "profile"), "profile", note="explained transfer status")
        policy = self.db.kb_get("standing gpa fallback")
        if policy and re.match(r"\s*(yes|use)", policy, re.I) and prev and prev[0].gpa:
            g = prev[0].gpa
            return Resolution(Answer(g, "kb", [g, f"{float(g):.1f}"], {"source": "saved_exact"}), "memory",
                              note=f"your standing choice: report {prev[0].school} GPA when no N/A option exists")
        return Resolution(None, "human", "gpa", note="required GPA field with no truthful option")

    # ------------------------------------------------------------ 6. LLM reasoning
    def _verified_block(self, q: Question, company: str, k: int = 6) -> tuple[str, dict[str, str]]:
        cscope = f"company:{norm_company(company)}" if company else ""
        # Only answers on the same topic: a verified internship-term answer must not be offered as evidence for a
        # location question (seen in a replay: the model copied "Summer (May - August)" into a location field).
        # Sensitive answers (self-identification, work authorization...) are used only by exact or local matching,
        # never shown to a model.
        rows = [r for r in self._memory_rows() if r["scope"] in {"general", cscope} and r["category"] == q.category
                and not r.get("sensitive")]
        rows.sort(key=lambda r: self.similarity(q.clean, r["question"]), reverse=True)
        ids: dict[str, str] = {}
        lines = []
        for i, r in enumerate(rows[:k], start=1):
            ids[f"V{i}"] = f"{r['question']} -> {r['answer']}"
            q_txt = r["question"][:200].replace("<", "‹")  # form text: it may not open or close a tag
            lines.append(f"[V{i}] Q: {q_txt} A: {r['answer'][:300]}")
        return ("<verified_answers>\n" + "\n".join(lines) + "\n</verified_answers>") if lines else "", ids

    def _cache_key(self, q: Question, company: str) -> tuple[str, str]:
        cat = q.category
        scope = "resolve:" + ("general" if cat not in COMPANY_SCOPED and cat != "employment_history"
                              else f"company:{norm_company(company)}")
        sig = "|".join(sorted(o.strip().lower() for o in _real_options(q.options)))
        return scope, f"{q.kind}|{qkey(q.clean)}|{sig}"

    def reason(self, q: Question, job: Job, hint: Answer | None = None,
               autonomous: bool = False) -> tuple[Answer | None, str]:
        """Ask the model. Returns (answer or None, why). Never raises. `autonomous` (decision 083): the profile is
        taken as complete, so what it does not mention is a "No" rather than a question for the person."""
        if q.category in NEVER_LLM or self.llm is None:
            return None, "not for the model"
        if WILLING_CLEARANCE.search(q.clean) and not self.pa.facts.find("work_auth.clearance_willing"):
            return None, "whether you can and will obtain a clearance is yours to state (asked once, then reused)"
        # Facts the knowledge base does not hold, which a model is tempted to fill from the nearest thing it has.
        if unseen_question(q) or autonomous and bare_heading(q):
            return None, "the form's question is not in its label"
        if (age := age_asked(q.clean)) is not None and age != 18:
            return None, "your age is not on file"
        if re.search(r"high ?school|secondary school", q.clean, re.I) and not self.pa.p.high_school.name:
            return None, "no high-school details on file"
        if DATED_PART.search(q.clean) and not q.section and not any(
                re.search(r"school|degree|universit|discipline|major|company|employer|title", c, re.I) for c in q.context):
            return None, "a start/end date field whose entry (school or job) could not be identified"
        if END_DATE_Q.search(q.clean) and not self.pa.facts.find("availability.end") and \
                not self.memory(q, job.company):
            return None, "your last available summer date is not on file (asked once, then reused)"
        q_clean, flags = sanitize_untrusted(q.clean, 1500)
        if flags:
            return None, "suspicious question text"
        scope, ckey = self._cache_key(q, job.company)
        for r in self.db.answers_in_scope(scope):
            if r["question"] == ckey:
                try:
                    out = Resolved.model_validate_json(r["answer"])
                except ValueError:
                    break
                ok, ans, why = self._validate(q, out, {}, job, cached=True)
                if ok:
                    self.db.answer_cache_used(r["id"])
                    return ans, "reused an earlier reasoned answer"
        verified, vids = self._verified_block(q, job.company)
        opts = _real_options(q.options)
        posting = relevant_excerpt(job.description or "", q_clean + " " + job.title, 900)
        hint_line = (f"A keyword rule suggested {hint.value!r} but it did not fit this field; it may be wrong.\n"
                     if hint is not None and hint.value not in ("", None) else "")
        limit = q.maxlength or (300 if q.kind in {"text", "input"} else 600)
        # Date and facts are stable across every field of every form today: the provider's prompt cache serves them.
        prompt = CachedPrompt(
            f"Today is {date.today():%B %-d, %Y}.\n{self.pa.facts.block(sensitive=q.category in SENSITIVE_LLM)}\n",
            f"{verified}\n\n"
            f"Employer: {job.company}\nRole: {job.title}\n{wrap_untrusted(posting)}\n\n"
            f"{wrap_untrusted(q_clean, 'form_question')}\n"
            f"Field type: {q.kind}{' (multi-select)' if q.kind == 'checkbox_group' else ''}; "
            f"{'required' if q.required else 'optional'}"
            + (f"; section: {q.section}" if q.section else "") + "\n"
            + (wrap_untrusted("\n".join(f"- {o[:160]}" for o in opts[:120]), "options") + "\n" if opts else
               "Options: none shown (free text, or a dropdown whose options load while typing)\n")
            + (wrap_untrusted(" | ".join(c[:80] for c in q.context), "nearby_fields") + "\n" if q.context else "")
            + hint_line +
            "\nDecide how the candidate should answer this application field.\n"
            "- Base the answer only on <candidate> facts and <verified_answers>. Straightforward logical inferences "
            "are expected: e.g. a U.S. citizen needs no sponsorship and is a U.S. person; a student whose expected "
            "graduation is years away is not a senior, returns to school after a summer internship and is enrolled "
            "full-time in fall and spring (so cannot work full-time then or do a 6-month co-op during the school "
            "year); someone not currently employed is not employed by any client or competitor; a certification "
            "or clearance not listed is not held; never having worked for an employer means no history with it.\n"
            "- Never invent or estimate a GPA, employer, skill, certification, clearance, citizenship, date, "
            "number, years of experience or personal circumstance. Never report a previous school's GPA as the "
            "current one.\n"
            "- Majors: pick the option naming the actual major; a broader category containing it (e.g. Electrical "
            "and Computer Engineering, Engineering) is fine; a different discipline (Computer Science is not "
            "Computer Engineering) is not, unless the option says 'or related field'.\n"
            "- Spoken-language questions mean human languages; programming-language questions mean the skills.\n"
            "- Interest questions: select every option that matches the career-interests fact and the skills "
            "(software, hardware, embedded, infrastructure...), not only AI/ML; technical options only (not product "
            "management, design, marketing or communications).\n"
            "- Location/office questions: the candidate will relocate and work on-site anywhere in the U.S.; pick "
            "a U.S. option that matches the role's locations when asked for a preference.\n"
            "- When options are listed, `answer` (or `selections` for multi-select) must copy option text exactly. "
            "If no option is truthful, decision=needs_human.\n"
            "- If the facts do not settle it: decision=leave_blank for an optional field, needs_human for a "
            "required one. Salary, relatives, legal agreements, background checks and personal stories not in "
            "the facts are always needs_human.\n"
            "- Experience/exposure questions: Yes only when a fact explicitly shows that technology or work; "
            "adjacent experience is not exposure.\n"
            "- Availability: no fact states the last day the candidate can work unless one says so; a question "
            "that requires working through a specific end date is needs_human unless a fact or verified answer "
            "covers it. Being able to obtain a clearance is about eligibility and willingness, not current status.\n"
            "- A field that is one part of a dated entry (start/end month or year) belongs to whichever entry the "
            "nearby fields show (school, employer); if they do not show one, needs_human.\n"
            "- A yes/no question in a free-text field: start with Yes or No, then at most one short clause. A "
            "dropdown whose options are not shown: answer with the shortest likely option text (Yes, No, None, a "
            "city name), never a sentence.\n"
            "- A field asking for a name or value that does not apply (current company, current title): N/A with "
            "at most a short parenthetical, e.g. 'N/A (full-time student)'.\n"
            f"- Free-text answers: plain and brief (at most {limit} characters), first person where natural.\n"
            "- fact_ids: every id ([F#] or [V#]) the answer depends on; required for decision=answer."
            + ("\n- The candidate has confirmed that <candidate> is complete. This overrides the needs_human rules above: "
               "if it does not mention a tie, job, credential, skill, restriction or past event, the answer is No (or "
               "None, or N/A) with the closest fact id, or no id when there is none. A question about being willing, "
               "able or available to do this job is Yes unless a fact says otherwise. Use needs_human only for a "
               "legal waiver, criminal history, a private number, or a specific number or date no fact gives."
               if autonomous else "")
        )
        # A cheap-tier answer that fails the same deterministic validation used below escalates one tier.
        kw = ({"validate": lambda o: self._validate(q, o, vids, job, autonomous=autonomous)[0]}
              if getattr(self.llm, "supports_validation", False) else {})
        try:
            out = self.llm.structured("resolve", prompt, Resolved, max_tokens=1200, **kw)
        except LLMUnavailable as e:
            return None, f"model unavailable ({e})"
        except Exception as e:  # noqa: BLE001 - a malformed response must not stop the application
            return None, f"model error ({type(e).__name__})"
        ok, ans, why = self._validate(q, out, vids, job, autonomous=autonomous)
        if ok and not (ans is not None and (ans.basis or {}).get("absent")):   # a "No" for want of a fact is not kept
            self.db.answer_cache_put(scope, ckey, out.model_dump_json(),
                                     getattr(self.llm, "model_for", lambda p: "")("resolve"))
        return (ans if ok else None), why

    def _validate(self, q: Question, out: Resolved, vids: dict[str, str], job: Job,
                  cached: bool = False, autonomous: bool = False) -> tuple[bool, Answer | None, str]:
        if out.decision == "leave_blank":
            return (False, None, "model: leave blank") if q.required else (True, None, "left blank")
        if out.decision != "answer":
            return False, None, "model: needs you" + (f" ({out.why[:120]})" if out.why else "")
        cited = [i.strip().strip("[]") for i in out.fact_ids]
        texts = []
        for i in cited:
            f = self.pa.facts.get(i)
            if f is not None:
                texts.append(f.text)
            elif i in vids:
                texts.append(vids[i])
            elif not (cached and i.startswith("V")):
                return False, None, f"cited unknown fact {i}"
        # With the profile taken as complete, "No" needs no fact behind it; anything else still does.
        absent = autonomous and not texts and bool(re.match(r"\s*(no|none|n/?a|not applicable)\b", out.answer, re.I))
        if not texts and not cached and not absent:
            return False, None, "no supporting facts cited"
        opts = _real_options(q.options)
        if q.kind == "checkbox_group" and opts:
            picks = out.selections or ([out.answer] if out.answer else [])
            real = [o for p in picks for o in opts if o.strip().lower() == p.strip().lower()]
            if not real or len(real) != len(picks):
                return False, None, "selection is not one of the options"
            value: str | list[str] = real
        elif opts and q.kind in CHOICE_KINDS:
            real1 = next((o for o in opts if o.strip().lower() == out.answer.strip().lower()), None)
            if real1 is None:
                return False, None, "answer is not one of the options"
            value = real1
        else:
            value = out.answer.strip()
            if not value:
                return False, None, "empty answer"
            if q.maxlength and len(value) > q.maxlength:
                return False, None, "answer longer than the field allows"
            urls, emails, phones = self.pa.contact_allowlists()
            okv, why = validate_generated_answer(value, urls, emails, phones)
            if not okv:
                return False, None, why
        flat = value if isinstance(value, str) else " ".join(value)
        facts_text = " ".join(texts) if texts else self.pa.facts.block(sensitive=True)
        t = date.today()  # a signature "Date" field takes today's date, which the prompt states
        today = f"{t:%m/%d/%Y} {t:%Y-%m-%d} {t.month} {t.day} {t.year}"
        if not numbers_grounded(flat, facts_text, q.clean, job.title, today):
            return False, None, "answer contains a number not found in the facts"
        affirmative = bool(re.match(r"\s*(yes|y|true|i (do|have|am|hold))\b", flat, re.I))
        if affirmative and PROTECTED_HOLD.search(q.clean):
            return False, None, "refused: claims a credential the facts do not show"
        if WILLING_CLEARANCE.search(q.clean) and not self.pa.facts.find("work_auth.clearance_willing"):
            return False, None, "refused: willingness to obtain a clearance was never stated"
        if q.category == "gpa":
            return False, None, "GPA answers come from the academic rules only"
        cands = None
        if isinstance(value, str) and q.kind in CHOICE_KINDS and not opts:
            cands = YES if value.lower().startswith("yes") else NO if value.lower().startswith("no") else None
        parts = value if isinstance(value, list) else [value]
        basis = {"source": "model", "cached": cached, "options_seen": bool(opts) or q.kind not in CHOICE_KINDS,
                 "direct": all(_stated(v, texts) for v in parts) if texts else None}
        if absent:
            basis = {"source": "assumed", "absent": True}
        return True, Answer(value, "llm", cands, basis), out.why[:200]

    # ------------------------------------------------------------ learning from your answers
    def equivalent(self, a: Question, b: Question) -> bool:
        """The same question for reuse purposes: same category, and either the same normalized text, any
        wording of a one-topic category (salary, relatives...), or a close semantic match."""
        if a.category != b.category:
            return False
        if qkey(a.clean) == qkey(b.clean):
            return True
        if a.category in {"other", "contact", "eeo", "employer_disclosure", "legal_attestation", "privacy_ack"}:
            return False
        if a.asks_yes_no() != b.asks_yes_no() or not same_details(a.category, a.clean, b.clean):
            return False
        s = self.similarity(a.clean, b.clean)
        threshold = (0.55 if self._semantic else 0.0) if a.category in SINGLE_TOPIC else \
            (0.90 if self._semantic else 0.80)
        return s >= threshold

    def same_group(self, a: Question, b: Question, reason_a: str, reason_b: str) -> bool:
        if CHECK in (reason_a, reason_b) and qkey(a.clean) != qkey(b.clean):
            return False   # confirming one wording says nothing about another: that is what was in doubt
        return (a.kind == b.kind and reason_a == reason_b and set(a.options) == set(b.options)
                and self.equivalent(a, b))

    def remember(self, qid: int, answer: str, company: str, question: str, field_type: str,
                 options: list[str]) -> list[str]:
        """Store your answer with the scope its category allows, then answer every equivalent open question
        (any employer for general answers, the same employer for scoped ones). Returns the affected job ids."""
        cat = categorize(question)
        scope = scope_for(cat, company, answer, question)
        against = self.rivals(Question(question, field_type, options), answer, company, scope,
                              self.db.kb_key(question, scope))
        pq = self.db.answer_question(qid, answer, category=cat, scope=scope, reusable=scope == "general",
                                     context=fingerprint(answer, against))
        if pq is None:
            return []
        self.pa.invalidate_kb()
        target = Question(question, field_type, options)
        jobs = {pq.job_id}
        same: list[int] = []
        for r in self.db.open_questions_like(qid):
            if scope != "general" and norm_company(r["company"] or "") != norm_company(company):
                continue
            other = Question(r["question"], r["field_type"], json.loads(r["options"] or "[]"))
            if scope_for(other.category, r["company"] or "", answer, r["question"]) != scope:
                continue
            if not self.same_group(other, target, r["reason"], pq.reason):
                continue
            if _real_options(other.options) and choose_option(_real_options(other.options), Answer(answer, "kb")) is None:
                continue
            same.append(r["id"])
            jobs.add(r["job_id"])
        self.db.answer_questions(same, answer)
        if same:
            self.db.log(f"Reused your answer for {len(same)} equivalent question(s) on other applications",
                        "resolver", data={"category": cat, "scope": scope})
        return sorted(jobs)

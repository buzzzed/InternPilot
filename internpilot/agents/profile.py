"""Candidate Profile Agent.

Holds the single source of truth about the applicant. Everything the agent says
about the candidate must trace back to this verified profile or to an answer the
user gave and the knowledge base stored. Provides:

* RAG retrieval over experience/project bullets
* deterministic answers for common application fields
* option matching for dropdowns/radios
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, model_validator

from ..db import Database, qkey
from ..embeddings import SYNONYMS, cosine, embed, similarity
from .confidence import Fit


class Address(BaseModel):
    street: str = ""
    city: str = ""
    state: str = ""
    state_abbr: str = ""
    zip: str = ""
    country: str = "United States"


class Language(BaseModel):
    name: str
    proficiency: str = ""   # native | fluent | professional | conversational | basic


class Personal(BaseModel):
    first_name: str = ""     # legal first name
    middle_name: str = ""
    last_name: str = ""      # legal last name
    preferred_name: str = ""
    email: str = ""
    phone: str = ""
    address: Address = Field(default_factory=Address)
    current_location: str = ""
    pronouns: str = ""       # kept for old files; voluntary self-identification lives in the private store
    links: dict[str, str] = Field(default_factory=dict)   # linkedin, github, portfolio, ...
    languages: list[Language] = Field(default_factory=list)


class WorkAuth(BaseModel):
    """Only what the person said. None means "not provided": nothing here is ever inferred from a resume, name,
    address or school. Stored encrypted (see private_store); never sent to an AI provider by default."""
    authorized_us: bool | None = None
    us_citizen: bool | None = None
    status: str = ""                         # e.g. "U.S. citizen", "Permanent resident" (voluntary)
    countries: list[str] = Field(default_factory=list)   # countries where authorized to work
    needs_sponsorship: bool | None = None    # now
    needs_sponsorship_future: bool | None = None
    has_clearance: bool | None = None
    clearance_level: str = ""
    willing_to_relocate: bool | None = None
    over_18: bool | None = None
    willing_to_obtain_clearance: bool | None = None
    willing_onsite: bool | None = None       # in-person / on-site work at any US office

    @model_validator(mode="before")
    @classmethod
    def _legacy_sponsorship(cls, data: Any) -> Any:
        # Profiles written before the split had one field that meant "now or in the future" (the facts said so).
        if isinstance(data, dict) and "needs_sponsorship" in data and "needs_sponsorship_future" not in data:
            data = {**data, "needs_sponsorship_future": data["needs_sponsorship"]}
        return data

    @property
    def sponsorship_future(self) -> bool | None:
        """'Now or in the future': yes if either is yes; no only when both are known to be no."""
        now, fut = self.needs_sponsorship, self.needs_sponsorship_future
        if now or fut:
            return True
        if now is False and fut is False:
            return False
        return None


class EEO(BaseModel):
    """Voluntary self-identification, filled in memory from the private store only for answers the person chose to
    share (policy "answer"). Never part of the facts block, matching, outreach or writing."""
    gender: str | None = None
    race: str | None = None
    hispanic_latino: bool | None = None
    veteran: bool | None = None
    disability: bool | None = None
    pronouns: str | None = None
    ask: list[str] = Field(default_factory=list)   # items the person wants to answer themselves each time


class Education(BaseModel):
    school: str = ""
    degree: str = ""          # e.g. "B.S."
    major: str = ""
    minor: str = ""
    concentration: str = ""
    start: str = ""
    end: str = ""             # graduation or transfer date ("May 2029", "Aug 2025")
    grad_month: str = ""      # expected graduation month (current school)
    grad_year: int | None = None
    status: str = ""          # enrolled | transferred | graduated | withdrawn
    standing: str = ""        # academic standing, when stated ("Good standing", "Dean's List")
    gpa: str | None = None
    gpa_scale: str = ""       # "4.0" when unstated
    gpa_status: str = ""      # "" (use gpa) | not_established | prefer_not
    current: bool = False
    honors: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    coursework: list[str] = Field(default_factory=list)


class Experience(BaseModel):
    title: str = ""
    company: str = ""
    employment_type: str = ""   # internship | full-time | part-time | research | leadership | volunteer ...
    location: str = ""
    start: str = ""
    end: str = ""
    current: bool = False
    bullets: list[str] = Field(default_factory=list)
    reason_for_leaving: str = ""   # only when the person volunteers it


class Project(BaseModel):
    name: str
    tech: list[str] = Field(default_factory=list)
    dates: str = ""
    url: str = ""
    bullets: list[str] = Field(default_factory=list)
    source: str = ""  # where the project's facts come from when not the resume (e.g. its GitHub repository)


class Preferences(BaseModel):
    start_date: str = ""                 # earliest start
    end_date: str = ""                   # latest end
    duration: str = ""                   # e.g. "10-12 weeks"
    hear_about: str = "Online job board"
    degree_level: str = "Bachelor's"
    target_terms: list[str] = Field(default_factory=lambda: ["Summer 2027"])
    # What to look for. When set, these drive discovery and matching (they override config.yaml `targets`).
    roles: list[str] = Field(default_factory=list)          # interest categories, strongest first (swe, embedded...)
    titles: list[str] = Field(default_factory=list)         # preferred job titles
    industries: list[str] = Field(default_factory=list)
    companies: list[str] = Field(default_factory=list)      # preferred
    excluded_companies: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    workplace: list[str] = Field(default_factory=list)      # remote | hybrid | onsite
    compensation: str = ""          # only used when an application asks; never inferred
    travel: str = ""
    schedule: str = ""              # full-time | part-time


class Writing(BaseModel):
    """How written answers should sound. Samples are the person's own writing; used as style reference only."""
    voice: str = ""          # e.g. "a motivated Georgia Tech Computer Engineering undergraduate"
    tone: str = ""           # e.g. "plain, specific, conversational but professional"
    avoid: list[str] = Field(default_factory=list)   # phrases never to use
    samples: list[str] = Field(default_factory=list)
    max_words: int | None = None


class Referral(BaseModel):
    """A referral the person confirmed: someone at this employer referred them. Only these ever answer "Yes"."""
    company: str
    name: str = ""            # who referred you, as the person wants it written
    email: str = ""
    relationship: str = ""    # e.g. "former teammate"; never sent unless a form asks


class HighSchool(BaseModel):
    name: str | None = None
    city: str | None = None
    grad_year: int | None = None


class KBEntry(BaseModel):
    q: str
    a: str


class CandidateProfile(BaseModel):
    personal: Personal = Field(default_factory=Personal)
    work_authorization: WorkAuth = Field(default_factory=WorkAuth)
    eeo: EEO = Field(default_factory=EEO)
    education: list[Education] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    skills: dict[str, list[str]] = Field(default_factory=dict)
    certifications: list[str] = Field(default_factory=list)
    achievements: list[str] = Field(default_factory=list)
    interests: list[str] = Field(default_factory=list)
    summary: str = ""
    preferences: Preferences = Field(default_factory=Preferences)
    writing: Writing = Field(default_factory=Writing)
    high_school: HighSchool = Field(default_factory=HighSchool)
    referrals: list[Referral] = Field(default_factory=list)
    answers: list[KBEntry] = Field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path) -> CandidateProfile:
        """profile.yaml plus the encrypted private sections (work authorization, self-identification) kept next
        to it. A missing file is an empty profile: a new account starts here and onboarding fills it in."""
        path = Path(path)
        raw = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
        from ..private_store import PrivateStore

        store = PrivateStore.for_profile(path)
        if store is not None:
            raw = store.merge(raw)
        return cls.model_validate(raw)


@dataclass
class Chunk:
    kind: str
    title: str
    text: str
    vec: Any  # np.ndarray (one embedding row)


@dataclass
class Answer:
    value: str | list[str]
    source: str           # profile | kb | rule
    candidates: list[str] | None = None  # alternative option phrasings for matching
    basis: dict[str, Any] | None = field(default=None, compare=False)  # evidence for agents/confidence.py


YES = ["Yes", "Y", "True"]
NO = ["No", "N", "False"]
DECLINE = ["Decline to self-identify", "I don't wish to answer", "Prefer not to say", "Decline", "Prefer not to answer",
           "I do not want to answer", "I don't want to answer", "I do not wish to answer", "Decline to answer",
           "I prefer not to answer", "I choose not to disclose", "Choose not to disclose", "Prefer not to disclose"]


ALL_US_LOCATIONS = "__ALL_US_LOCATIONS__"
# "Are you a current college student majoring in…?" is a yes/no question, never "which school?".
# "Will you (now or in the future) require ...?" asks about needing sponsorship; fine print such as "verification
# will be required upon hire" does not.
ASKS_REQUIRE = r"\b(will|do|would|does) you\b.{0,30}\brequire"
YES_NO_START = re.compile(r"^\W*(are|is|do|does|did|will|would|can|could|have|has|were|was)\b")
NON_US_LOCATION = re.compile(r"international|remote|canada|london|uk\b|europe|india|toronto|other|outside", re.I)


# "Are you located in Maryland and open to a hybrid schedule?" asks where the person lives. "... or willing to
# relocate" does not: moving is a yes.
_LIVES = re.compile(r"^\W*(?:are|do) you (?:currently |presently |already |now )?(?:located|based|living|live|reside|residing)"
                    r"\b\W+(?:in|within|near|around|at)\b(?P<place>.*)$", re.I | re.S)
_OR_MOVE = re.compile(r"\bor,?\s+(?:(?:are|do|would|will|can|be|you|currently|otherwise) ){0,3}(?:willing|able|open|plan\w*|prepared|relocat\w*|move|moving|commut\w*)\b", re.I | re.S)


_AGE = re.compile(r"\b(1[3-9]|2\d)\b\s*(?:years?|yrs?)?\s*(?:of age\b|old\b|(?:or|and) (?:older|over|above)\b)|"
                  r"\bage of (1[3-9]|2\d)\b", re.I)


def age_asked(label: str) -> int | None:
    """The age a question is about ("Are you 16 years or older?" -> 16), or None when it is not about age."""
    m = _AGE.search(label or "")
    return int(m.group(1) or m.group(2)) if m else None


def lives_question(label: str) -> str | None:
    """The place a yes/no question asks whether the person lives in, or None when it asks something else."""
    m = _LIVES.match(" ".join((label or "").split()))
    if not m or _OR_MOVE.search(m["place"]):
        return None
    return re.split(r"\band\s+(?:are |be )?(?:you )?(?:open|willing|able|available|comfortable)\b", m["place"], flags=re.I)[0]


def _yn(b: bool | None) -> Answer | None:
    if b is None:
        return None
    return Answer("Yes" if b else "No", "profile", YES if b else NO)



def _degree_aliases(degree: str) -> list[str]:
    """Option wordings for the level of a stated degree ("Master of Science" -> "Master's Degree"). Only the same
    level: a Master's student is never filled in as a Bachelor's."""
    d = (degree or "").lower()
    if re.search(r"master|^m\.?\s?(s|sc|eng|e|a)\b|^meng\b|^mba\b", d):
        return ["Master's Degree", "Master's", "Masters", "Master of Science", "MS", "M.S.", "Graduate"]
    if re.search(r"doctor|^ph\.?\s?d", d):
        return ["Doctorate", "Doctoral Degree", "Ph.D.", "PhD", "Doctor of Philosophy", "Graduate"]
    if re.search(r"associate|^a\.?\s?(a|s)\.?$", d):
        return ["Associate's Degree", "Associate's", "Associate"]
    if re.search(r"bachelor|undergrad|^b\.?\s?(s|sc|a|eng|e|ach|se)\b", d):
        return ["Bachelor's Degree", "Bachelor's", "Bachelors", "BS", "B.S.", "Undergraduate"]
    return []

class ProfileAgent:
    def __init__(self, profile: CandidateProfile, db: Database | None = None, facts_path: str | Path | None = None,
                 resume_path: str | Path | None = None):
        self.p = profile
        self.db = db
        self.facts_path = facts_path
        self.resume_path = resume_path
        self.chunks = self._build_chunks()
        self._kb_cache: list[tuple[str, str, Any]] | None = None
        self._facts: Any = None
        self._resume_hash: tuple[tuple[str, float, int], str] | None = None

    @property
    def facts(self):  # -> CandidateKB (imported lazily: candidate.py imports this module)
        """The sourced candidate knowledge base, built once and shared by every worker."""
        if self._facts is None:
            from .candidate import CandidateFacts, CandidateKB

            self._facts = CandidateKB(self.p, CandidateFacts.load(self.facts_path))
        return self._facts

    def reload_facts(self) -> None:
        self._facts = None

    def resume_sha256(self) -> str | None:
        """SHA-256 of the resume file the agent uploads (re-hashed only when the file changes)."""
        if not self.resume_path:
            return None
        path = Path(self.resume_path)
        try:
            st = path.stat()
        except OSError:
            return None
        key = (str(path.resolve()), st.st_mtime, st.st_size)
        if self._resume_hash is None or self._resume_hash[0] != key:
            self._resume_hash = (key, hashlib.sha256(path.read_bytes()).hexdigest())
        return self._resume_hash[1]

    @property
    def fingerprint(self) -> str:
        """Short hash of everything the agent knows about the candidate: the facts block (profile.yaml and
        candidate.yaml) and the resume file. Generated answers are cached under it, so editing the profile or
        replacing the resume, by any route, retires answers written from the old version."""
        h = hashlib.sha256(self.facts.block(sensitive=True).encode())
        h.update((self.resume_sha256() or "").encode())
        return h.hexdigest()[:12]

    # ------------------------------------------------------------ facts
    @property
    def current_edu(self) -> Education:
        for e in self.p.education:
            if e.current:
                return e
        return self.p.education[0] if self.p.education else Education()

    @property
    def grad_year(self) -> int | None:
        return self.current_edu.grad_year

    def class_standing(self, today: date | None = None) -> str:
        today = today or date.today()
        gy = self.grad_year or today.year + 2
        # Academic year ends in May; years remaining after the current one.
        ay_end = today.year + (1 if today.month >= 8 else 0)
        remaining = gy - ay_end
        return {0: "senior", 1: "junior", 2: "sophomore", 3: "freshman"}.get(remaining, "student")

    def skills_flat(self) -> set[str]:
        out: set[str] = set()
        for vals in self.p.skills.values():
            for s in vals:
                s2 = s.lower().strip()
                out.add(s2)
                if s2 in SYNONYMS:
                    out.add(SYNONYMS[s2])
        for pr in self.p.projects:
            for t in pr.tech:
                out.add(t.lower())
                if t.lower() in SYNONYMS:
                    out.add(SYNONYMS[t.lower()])
        return out

    def contact_allowlists(self) -> tuple[list[str], list[str], list[str]]:
        urls = [u for u in self.p.personal.links.values() if u]
        urls += [p.url for p in self.p.projects if p.url]
        urls = urls + [u if u.startswith("http") else "https://" + u for u in urls]
        return urls, [self.p.personal.email], [self.p.personal.phone] if self.p.personal.phone else []

    def _build_chunks(self) -> list[Chunk]:
        chunks: list[Chunk] = []
        for x in self.p.experience:
            for b in x.bullets:
                t = f"{x.title} at {x.company}: {b}"
                chunks.append(Chunk("experience", f"{x.title} @ {x.company}", t, embed(t)))
        for pr in self.p.projects:
            for b in pr.bullets:
                t = f"Project {pr.name} ({', '.join(pr.tech)}): {b}"
                chunks.append(Chunk("project", pr.name, t, embed(t)))
        for e in self.p.education:
            t = f"{e.degree} in {e.major} at {e.school}. " + " ".join(e.notes) + " Coursework: " + ", ".join(e.coursework)
            chunks.append(Chunk("education", e.school, t, embed(t)))
        return chunks

    def retrieve(self, query: str, k: int = 5, kinds: set[str] | None = None) -> list[tuple[float, Chunk]]:
        qv = embed(query)
        scored = [(cosine(qv, c.vec), c) for c in self.chunks if not kinds or c.kind in kinds]
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[:k]

    def candidate_block(self, query: str | None = None, k: int = 8) -> str:
        """Verified-facts block for LLM prompts: every sourced fact (education kept per institution, GPA status,
        languages, availability...), plus the resume bullets most relevant to `query` when one is given."""
        block = self.facts.block()
        if not query:
            return block
        rel = [c.text for _, c in self.retrieve(query, k=k, kinds={"experience", "project"})]
        return block + "\n<most_relevant>\n" + "\n".join("- " + t for t in rel) + "\n</most_relevant>"

    # ------------------------------------------------------------ knowledge base
    def _kb(self) -> list[tuple[str, str, list[float]]]:
        if self._kb_cache is None:
            entries = [(e.q, e.a) for e in self.p.answers]
            if self.db:
                # Only answers that hold for any employer: an answer given for one company ("why us?", "which of
                # our offices?") must never be offered to another one by a fuzzy match.
                entries += [(r["question"], r["answer"]) for r in self.db.kb_all(usable_only=True)
                            if (r.get("scope") or "general") == "general" and r.get("reusable", 1)]
            self._kb_cache = [(q, a, embed(q)) for q, a in entries]
        return self._kb_cache

    def invalidate_kb(self) -> None:
        self._kb_cache = None

    def kb_lookup(self, question: str, threshold: float = 0.80) -> str | None:
        if self.db:
            exact = self.db.kb_get(question)
            if exact is not None:
                return exact
        key = qkey(question)
        best, best_s = None, 0.0
        qv = embed(question)
        for q, a, v in self._kb():
            if qkey(q) == key:
                return a
            s = cosine(qv, v)
            if s > best_s:
                best, best_s = a, s
        return best if best_s >= threshold else None

    # ------------------------------------------------------------ field answers
    MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
              "November", "December"]

    def _lives_in(self, place: str) -> bool | None:
        """Whether the profile's own location is in `place`; None when the profile has no location."""
        addr, cur = self.p.personal.address, self.p.personal.current_location
        parts = [x.strip() for x in cur.split(",")] if cur else [addr.city]
        names = [x for x in (*parts, addr.state) if len(x) > 2]
        codes = {x for x in (*parts, addr.state_abbr) if len(x) == 2 and x.isupper()}
        if not names and not codes:
            return None
        if re.search(r"\b(united states|u\.?s\.?a?|america)\b", place, re.I):
            return "united states" in (addr.country or "").lower()
        return any(re.search(rf"\b{re.escape(n)}\b", place, re.I) for n in names) or \
            any(re.search(rf"\b{c}\b", place) for c in codes)

    def _dated_part(self, lab: str, start: str, end: str) -> Answer | None:
        """'Start date month' / 'End date year' style fields from 'May 2023'-style dates."""
        m = re.search(r"\b(start|from|begin|end|to|finish|graduation)\b.*\b(month|year)\b", lab)
        if not m:
            return None
        which = start if m.group(1) in {"start", "from", "begin"} else end
        mm = re.match(r"\s*([A-Za-z]+)\.?\s+(\d{4})", which or "")
        if not mm:
            return None
        full = next((x for x in self.MONTHS if x.lower().startswith(mm.group(1).lower()[:3])), mm.group(1))
        if re.search(r"\bmonth\b", lab) and re.search(r"\byear\b", lab):     # "graduation month and year"
            return Answer(f"{full} {mm.group(2)}", "profile", [f"{full} {mm.group(2)}", mm.group(2)])
        if m.group(2) == "year":
            return Answer(mm.group(2), "profile")
        return Answer(full, "profile", [full, full[:3], str(self.MONTHS.index(full) + 1) if full in self.MONTHS else full])

    def _earliest_start(self) -> tuple[int, int] | None:
        m = re.search(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(20\d\d)",
                      self.p.preferences.start_date or "", re.I)
        if not m:
            return None
        return int(m.group(2)), [x[:3].lower() for x in self.MONTHS].index(m.group(1).lower()[:3]) + 1

    def _off_cycle(self, lab: str) -> Answer | None:
        """Yes/no questions about working outside the summer: a 6-month co-op, starting immediately or before
        the earliest start date, full-time during the fall, or spring plus summer. A student enrolled until a
        later graduation cannot, so the truthful answer is No."""
        if not YES_NO_START.match(lab) and not re.search(r"\?\s*$", lab):
            return None
        e = self.current_edu
        years = [int(y) for t in self.p.preferences.target_terms for y in re.findall(r"\b(20\d\d)\b", t)]
        enrolled = bool(e.grad_year and years and int(e.grad_year) > max(years))
        earliest = self._earliest_start()
        if not enrolled or earliest is None:
            return None
        if re.search(r"\b(6|six|5|five|7|seven|8|eight)(\s*[-–]\s*\d+)?[- ]months?", lab) or re.search(r"\bco-?op\b", lab) and \
                not re.search(r"summer", lab):
            return _yn(False)
        if re.search(r"start(ing)? (immediately|right away|asap|now)\b", lab):
            return _yn(False)
        if re.search(r"full[- ]time\b.{0,40}\b(fall|autumn|spring|winter|school year|academic year)", lab) or \
                re.search(r"\b(fall|spring)\b.{0,25}\bfull[- ]time", lab):
            return _yn(False)
        if re.search(r"\bspring\b.{0,20}\b(and|&|plus)\b.{0,20}\bsummer\b", lab):
            return _yn(False)
        mons = [x[:3].lower() for x in self.MONTHS]
        for m in re.finditer(r"\b(by|before|in|starting|from|start(ing)? (in|by))\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|"
                             r"oct|nov|dec)[a-z]*\.?,?\s+(20\d\d)", lab):
            ym = (int(m.group(5)), mons.index(m.group(4)) + 1)
            if ym < earliest and re.search(r"start|begin|available", lab):
                return _yn(False)
        return None

    def referral_for(self, company: str) -> Referral | None:
        """The person's confirmed referral at this employer ("Acme" matches "Acme Robotics, Inc."), or None."""
        def norm(x: str) -> str:
            x = re.sub(r"[^a-z0-9 ]", " ", (x or "").lower())
            return " ".join(w for w in x.split() if w not in {"inc", "llc", "ltd", "corp", "corporation", "co", "the",
                                                               "company", "plc", "gmbh"})
        want = norm(company)
        if not want:
            return None
        # Exact match after normalising ("Acme Robotics, Inc." == "acme robotics"). Never a substring: a referral at
        # "Block" must not answer for "H&R Block", nor one at "Scale AI" for a company called "AI".
        return next((r for r in self.p.referrals if norm(r.company) == want), None)

    def answer(self, label: str, field_type: str = "text", company: str = "", section: str = "",
               source: str = "", use_kb: bool = True) -> Answer | None:
        """Deterministic answer for a form field label, or None if unknown."""
        lab = " ".join((label or "").lower().replace("*", " ").replace("✱", " ").split())
        p, wa, eeo = self.p, self.p.work_authorization, self.p.eeo
        e = self.current_edu
        addr = p.personal.address
        links = {k.lower(): v for k, v in p.personal.links.items()}

        def has(*pats: str) -> bool:
            return any(re.search(pt, lab) for pt in pats)

        # --- knowledge base first: user-verified answers override rules (the resolver does this itself, with
        # category and employer scoping, and passes use_kb=False)
        if use_kb:
            kb = self.kb_lookup(label)
            if kb is not None:
                return Answer(kb, "kb")

        # GPA is per institution and may not exist yet at the current school: the resolver's academic step
        # decides it with the field's options in view. No keyword rule below may answer it.
        if has(r"\bgpa\b", r"grade point"):
            return None

        # --- structured history blocks (Greenhouse "Employment" / "Education" sections)
        if section == "employment" and p.experience:
            x = next((x for x in p.experience if re.search(r"intern|engineer|developer|research", x.title, re.I)),
                     p.experience[0])
            got = self._dated_part(lab, x.start, x.end)
            if got is not None:
                return got
            if has(r"company", r"employer", r"organi[sz]ation"):
                return Answer(x.company, "profile")
            if has(r"title", r"position", r"role"):
                return Answer(x.title, "profile")
            if has(r"current(ly)? (work|role|position|employ)"):
                return _yn(False)
        if section == "employment" and has(r"\b(start|end|from|to)\b.*\b(date|month|year)\b", r"company", r"employer",
                                           r"\btitle\b", r"position"):
            return None  # an employment entry the profile doesn't have (or a part of one it can't read): ask
        if section == "education":
            got = self._dated_part(lab, e.start, e.end)
            if got is not None:
                return got
        if not section and has(r"\b(start|end|from|to) date\b.*\b(month|year)\b"):
            return None  # "Start date year" belongs to an education or employment entry we could not identify

        # Open-ended prompts ("Technical accomplishments - school/internships", "describe a challenge") are
        # written answers, never a single profile fact: let the response agent or the user handle them.
        # Choice fields are never open-ended, even when phrased "Please tell us how you heard…".
        if field_type in {"text", "textarea", "input", "email", "url"} and has(r"accomplishment", r"\bdescribe\b", r"tell us", r"\bexplain\b", r"elaborate", r"\bwhy\b",
               r"challenge", r"\bproud\b", r"\bexample\b", r"what (kind|type) of (company|work|team)",
               r"resonat", r"how (has|have|did) (it|this|that|they) ", r"in your own words", r"\bshare\b"):
            return None

        # --- referrals, before identity: "Referrer's full name" is never the candidate's own name
        ref = self.referral_for(company)
        if has(r"^(were|are|have|did) you\b.*\breferr") or has(r"referred by (a|an) (current )?.*employee") \
                or has(r"^(do you have|is there) (a|an) (employee )?referr"):
            # Only a referral the person confirmed for this employer is a "Yes"; with none recorded it is "No".
            return Answer("Yes", "profile", YES) if ref else Answer("No", "rule", NO)
        if has(r"(who|name of (the )?(person|employee)) (referred|that referred|who referred)") or (
                has(r"\breferr") and has(r"\bname\b", r"\bfirst\b", r"\blast\b", r"e-?mail", r"phone", r"contact",
                                       r"\btitle\b", r"position", r"department", r"relationship", r"\bwho\b")):
            # A field about the referrer. Never fall through to identity rules (the candidate's own details).
            if ref is None:
                return None  # no confirmed referral here: a required "who referred you" goes to the person
            first, _, last = ref.name.strip().partition(" ")
            if has(r"e-?mail"):
                val = ref.email
            elif has(r"relationship", r"how do you know"):
                val = ref.relationship
            elif has(r"\bfirst\b", r"given"):
                val = first
            elif has(r"\blast\b", r"surname", r"family"):
                val = last.strip()
            elif has(r"phone", r"\btitle\b", r"position", r"department", r"contact"):
                val = ""  # not something the person recorded
            else:
                val = ref.name
            return Answer(val, "profile") if val else None

        # --- identity & contact
        if has(r"preferred (first )?name", r"nickname"):
            return Answer(p.personal.preferred_name or p.personal.first_name, "profile")
        if has(r"\bfirst name\b", r"given name", r"^first$"):
            return Answer(p.personal.first_name, "profile")
        if has(r"\blast name\b", r"surname", r"family name", r"^last$"):
            return Answer(p.personal.last_name, "profile")
        if has(r"^(full |legal )?name$", r"full name", r"legal name", r"^your name"):
            return Answer(f"{p.personal.first_name} {p.personal.last_name}", "profile")
        if has(r"e-?mail"):
            return Answer(p.personal.email, "profile")
        if has(r"\bphone\b", r"\bmobile\b", r"\bcell(phone)?\b") and len(lab) <= 90:  # "excellence" is not "cell"
            return Answer(p.personal.phone, "profile") if p.personal.phone else None
        if has(r"linkedin"):
            return Answer(links.get("linkedin", ""), "profile") if links.get("linkedin") else None
        if has(r"github"):
            return Answer(links.get("github", ""), "profile") if links.get("github") else None
        if has(r"portfolio", r"personal (web)?site", r"^website", r"other website", r"\burl\b"):
            v = links.get("website") or links.get("portfolio") or links.get("github")
            return Answer(v, "profile") if v else None
        # --- voluntary self-identification: only what the person chose to share; an item they asked to answer
        # themselves goes to them; anything not provided is declined (never assumed either way).
        # "List the details of your accommodation request. If no disability ... accommodation is required, type N/A" asks
        # about a request, never for the self-identification answer: that must not be typed into it.
        if has(r"\baccommodations?\b") and has(r"\brequest\b", r"\brequire[ds]?\b", r"\bneed(ed)?\b") \
                and not has(r"housing", r"relocation", r"self[- ]identif"):
            return None
        asks = set(eeo.ask)
        if has(r"pronoun"):
            if "pronouns" in asks:
                return None
            v = eeo.pronouns or p.personal.pronouns
            return Answer(v, "profile") if v else Answer(DECLINE[0], "profile", DECLINE)
        for item, pats in (("hispanic_latino", (r"hispanic", r"latin[oxa]")),
                           ("race", (r"\brace\b", r"ethnicity", r"\bethnic\b", r"racial")), ("gender", (r"\bgender\b", r"\bsex\b")),
                           ("veteran", (r"veteran",)), ("disability", (r"disabilit",))):
            if item in asks and has(*pats):
                return None

        # --- EEO / demographics (only what the user explicitly provided)
        if has(r"hispanic", r"latin[oxa]"):
            if eeo.hispanic_latino is None:
                return Answer(DECLINE[0], "profile", DECLINE)
            return Answer("No" if not eeo.hispanic_latino else "Yes", "profile",
                          (["No", "Not Hispanic or Latino"] if not eeo.hispanic_latino else ["Yes", "Hispanic or Latino"]))
        if has(r"\brace\b", r"ethnicity", r"\bethnic\b", r"racial"):
            if not eeo.race:
                return Answer(DECLINE[0], "profile", DECLINE)
            cands = [eeo.race]
            if re.search(r"two or more|multi", eeo.race, re.I):
                cands += ["Two or More Races", "Two or more races (Not Hispanic or Latino)", "Multiracial", "Two or More"]
            return Answer(eeo.race, "profile", cands)
        if has(r"\bgender\b", r"\bsex\b"):
            if not eeo.gender:
                return Answer(DECLINE[0], "profile", DECLINE)
            alt = {"male": ["Man", "Male"], "female": ["Woman", "Female"]}.get(eeo.gender.lower(), [])
            return Answer(eeo.gender, "profile", [eeo.gender, eeo.gender.split()[0], *alt])
        if has(r"veteran"):
            if eeo.veteran is None:
                return Answer(DECLINE[0], "profile", DECLINE)
            if not eeo.veteran:
                return Answer("I am not a protected veteran", "profile",
                              ["I am not a protected veteran", "I am not a veteran", "Not a protected veteran",
                               "I am not a Veteran", "No"])
            return Answer("I identify as one or more of the classifications of protected veteran", "profile",
                          ["protected veteran", "Yes"])
        if has(r"disabilit"):
            if eeo.disability is None:
                return Answer(DECLINE[0], "profile", DECLINE)
            if not eeo.disability:
                return Answer("No, I do not have a disability", "profile",
                              ["No, I do not have a disability and have not had one in the past",
                               "No, I don't have a disability", "No, I do not have a disability", "No"])
            return Answer("Yes, I have a disability", "profile", ["Yes, I have a disability", "Yes"])

        # --- work authorization
        if has(r"work authori[sz]ation status", r"citizenship status", r"immigration status", r"residency status") \
                and not has(r"sponsor", r"petition", r"on your behalf", ASKS_REQUIRE):
            if wa.us_citizen:
                return Answer("U.S. Citizen", "profile", ["US Citizen or Permanent Resident", "U.S. Citizen",
                                                          "US Citizen", "United States Citizen", "Citizen"])
            return None
        if has(r"(what|which) (type|kind) of visa", r"type of visa", r"what visa", r"visa (type|status)") \
                and wa.us_citizen and not has(r"sponsor", ASKS_REQUIRE, r"u\.?s\.? person"):
            return Answer("N/A - I am a US citizen", "profile",
                          ["A citizen of the U.S.", "Citizen of the United States", "N/A - I am a US citizen", "N/A", "Not applicable", "US citizen", "None"])
        if has(r"\bu\.?s\.? persons?\b") and not has(r"sponsor"):
            # Export-control definition (citizen, national, green card, refugee, asylee). Its fine print mentions
            # visas, so it must be decided before the sponsorship rule. A citizen is one; anyone else is asked.
            return _yn(True) if wa.us_citizen else None
        # "Authorized to work ... without (visa) sponsorship?" is an authorization question: yes only when the person
        # is authorized and needs no sponsorship now or later. It must not fall to the sponsorship rule, which would
        # answer "do you need sponsorship?" and invert it.
        if has(r"authori[sz]ed|eligible|right|able|permitted") and \
                has(r"without (the need for |requiring |needing |any )?(current or future |future )?(visa |employer )?"
                    r"sponsorship", r"without (requiring|needing) (a )?(visa|sponsor)"):
            if wa.authorized_us is None or wa.needs_sponsorship is None:
                return None
            return _yn(bool(wa.authorized_us and not wa.needs_sponsorship and wa.sponsorship_future is not True))
        if has(r"sponsor", r"\bvisa\b", r"h-?1b", r"immigration"):
            if has(r"future", r"now or", r"at any (point|time)", r"will you", r"eventually", r"later"):
                return _yn(wa.sponsorship_future)
            return _yn(wa.needs_sponsorship)
        if has(r"authori[sz]ed to work", r"legally (authorized|eligible|able) to work", r"eligible to work",
               r"right to work", r"work authori[sz]ation"):
            return _yn(wa.authorized_us)
        if has(r"u\.?s\.? citizen", r"citizenship", r"us person", r"u\.s\. person"):
            return _yn(wa.us_citizen)
        if has(r"clearance (status|level)", r"(current|most recent).{0,20}clearance") and wa.has_clearance is False:
            return Answer("None", "profile", ["None", "No clearance", "No Clearance", "N/A", "Not applicable",
                                              "I do not have a clearance", "No"])
        if has(r"(active|current).*clearance", r"hold.*clearance", r"possess.*clearance"):
            return _yn(wa.has_clearance)
        if has(r"(obtain|eligible for).*clearance", r"clearance"):
            return _yn(wa.willing_to_obtain_clearance)
        if has(r"(are|have) you (a |an )?(currently )?(transitioning )?(service member|active[- ]duty|served in the)",
               r"transitioning service member", r"member of the (u\.?s\.? )?armed forces"):
            if eeo.veteran is False:
                return Answer("No", "profile", NO)
            return None
        if has(r"export control", r"\bitar\b", r"\bear\b", r"u\.?s\.? person"):
            if wa.us_citizen:
                return Answer("Yes", "profile", ["A United States Citizen", "U.S. Citizen", "US Citizen",
                                                 "United States Citizen", "U.S. Person", "Yes"])
            return None
        # "Please provide your permanent address (city, state, zip code). We use this ... for relocation assistance":
        # an address to type, not a relocation question.
        if has(r"\b(permanent|home|mailing|residential|physical) address\b") and not YES_NO_START.match(lab) \
                and field_type in {"text", "input", "textarea", "combobox"} and addr.city:
            region = " ".join(x for x in (addr.state_abbr or addr.state, addr.zip) if x)
            if has(r"city,? state") or not addr.street:
                return Answer(", ".join(x for x in (addr.city, region) if x), "profile")
            return Answer(", ".join(x for x in (addr.street, addr.city, region) if x), "profile")
        # Office pick-lists ("Preferred Work Location", "Which of our offices would you work from?")
        if field_type in {"checkbox_group", "radio", "select", "combobox"} and wa.willing_onsite and wa.willing_to_relocate \
                and has(r"(preferred )?work location", r"office\(s\)", r"which (of our )?offices?",
                        r"locations? (would|are) you (willing|open|interested)", r"(relocate|work from) .*select all"):
            return Answer(ALL_US_LOCATIONS, "profile")
        # A hiring-process accommodation is a personal (disability-related) matter, never a location question.
        if has(r"\baccommodations?\b") and not has(r"housing", r"relocation"):
            return None
        if (place := lives_question(label)) is not None:
            return _yn(self._lives_in(place))
        # "Relocate to NYC for 6-12 months starting October 2026?": the dates decide it, not willingness to move.
        if has(r"relocat", r"in[- ]person", r"on[- ]?site", r"in the office") and (off := self._off_cycle(lab)):
            return off
        if has(r"in[- ]person", r"on[- ]?site", r"in the office", r"office locations?", r"(days|times) (a|per) week",
               r"commute", r"hybrid") and not has(r"interviews?\b"):
            if wa.willing_onsite is not None:
                return _yn(wa.willing_onsite)
        if has(r"relocat"):
            return _yn(wa.willing_to_relocate)
        if (age := age_asked(label)) is not None and age != 18:
            return _yn(True) if age < 18 and wa.over_18 else None    # over 18 settles 16; it says nothing about 21
        if has(r"\b(are you|am i|i am|i'm)\b.{0,25}\b(under|younger than|below)\b.{0,15}\b18\b"):
            return _yn(None if wa.over_18 is None else not wa.over_18)
        if has(r"18 years", r"at least 18", r"over 18", r"legal age", r"(over|above|reached) the age of (18|eighteen)",
               r"\b18\b.{0,12}\b(or older|or over|and over)"):
            return _yn(wa.over_18)

        # --- education
        if has(r"high ?school", r"secondary school"):
            hs = p.high_school
            if has(r"year", r"graduat") and not has(r"name"):
                return Answer(str(hs.grad_year), "profile") if hs.grad_year else None
            if has(r"city", r"location"):
                return Answer(hs.city, "profile") if hs.city else None
            return Answer(hs.name, "profile") if hs.name else None
        # "When did you begin / expect to complete your current degree program? (MM/YYYY)": a date, not the degree.
        began = has(r"when did you (begin|start)", r"\b(start|begin)(ning)? date\b", r"date (you )?(began|started)")
        ends = has(r"when do you expect to (complete|finish)", r"expected (completion|end) date", r"completion date")
        if (began or ends) and has(r"degree", r"program", r"school", r"universit", r"college", r"studies") \
                and not has(r"internship", r"employ", r"job\b", r"work"):
            mm = re.match(r"\s*([A-Za-z]{3})[a-z]*\.?\s+(\d{4})", (e.start if began else e.end) or "")
            if not mm or has(r"dd"):
                return None  # no day on file
            n = [x[:3].lower() for x in self.MONTHS].index(mm.group(1).lower()) + 1
            full = self.MONTHS[n - 1]
            if has(r"mm/yyyy", r"mm/yy\b"):
                return Answer(f"{n:02d}/{mm.group(2)}", "profile")
            if has(r"\byear\b") and not has(r"month"):
                return Answer(mm.group(2), "profile")
            return Answer(f"{full} {mm.group(2)}", "profile", [f"{full} {mm.group(2)}", f"{n:02d}/{mm.group(2)}"])
        if has(r"graduation (date|year|month)", r"expected graduation",
               r"\bwhen (do|will|are|would) you (currently )?((expect|plan|anticipate|hope|intend|due|expecting|planning)( to)? )?graduat",
               r"grad(uation)? date", r"anticipated graduation", r"\b(month|year|date)s?\b.{0,20}\bof graduation"):
            season = {"december": "Winter", "january": "Winter", "february": "Winter", "march": "Spring",
                      "april": "Spring", "may": "Spring", "june": "Summer", "july": "Summer", "august": "Summer",
                      }.get((e.grad_month or "").lower(), "Fall")
            if has(r"month") and has(r"year"):  # "expected month and year of graduation"
                # When every listed term is earlier than yours, "Future graduation date" is the truthful choice.
                return Answer(f"{e.grad_month} {e.grad_year}", "profile",
                              [f"{e.grad_month} {e.grad_year}", f"{season} {e.grad_year}", str(e.grad_year),
                               "Future Graduation Date", "Future", "Later"])
            if field_type in {"number"} or has(r"year"):
                return Answer(str(e.grad_year), "profile")
            if has(r"month"):
                return Answer(e.grad_month, "profile")
            return Answer(f"{e.grad_month} {e.grad_year}", "profile",
                          [f"{e.grad_month} {e.grad_year}", str(e.grad_year)])
        # Before the school-name rule: "Will you be enrolled in a university…?" is a yes/no question. Enrolled at
        # the time of the internship only if graduation comes after it; a student graduating first is asked.
        if has(r"will you (still )?be (a student|enrolled)", r"enrolled .{0,40}(at the time of|during) (the|this|your)"):
            years = [int(y) for t in p.preferences.target_terms for y in re.findall(r"\b(20\d\d)\b", t)]
            gm = next((i for i, m in enumerate(self.MONTHS, 1) if (e.grad_month or "").lower()[:3] == m.lower()[:3]), 0)
            if e.grad_year and years and (int(e.grad_year) > max(years) or
                                          (int(e.grad_year) == max(years) and gm >= 10)):
                return Answer("Yes", "profile", YES)  # graduates after the internship (a December graduate counts)
            return None
        if has(r"currently (enrolled|a student|pursuing)", r"are you a (current )?student", r"enrolled in"):
            return Answer("Yes", "profile", YES) if e.current else None
        if has(r"embargoed countr") and not has(r"if you answered"):
            # A U.S. citizen is not a "foreign person" for deemed-export purposes.
            return _yn(False) if wa.us_citizen else None
        if has(r"\btext (me|message)", r"\bsms\b", r"opt[- ]in to (text|sms)", r"newsletter",
               r"marketing (emails?|communications)", r"talent community"):
            return Answer("No", "rule", ["No"])  # a messaging preference: off unless you save a different answer
        if has(r"return(ing)? to (school|university|college|campus|your studies)", r"continue (your )?(academic )?studies",
               r"(go|going) back to school"):
            years = [int(y) for t in p.preferences.target_terms for y in re.findall(r"\b(20\d\d)\b", t)]
            if e.grad_year and years and int(e.grad_year) > max(years):
                return _yn(True)
            return None
        # Before the school-name rule: "Current year in school" asks for a class year, not the school.
        if has(r"class standing", r"year in (school|college|university)", r"current (academic |school )?year",
               r"class year", r"class level", r"year of study"):
            st = self.class_standing().capitalize()
            return Answer(st, "profile", [st, f"{st} year", st[:2]])
        if has(r"academic standing", r"good standing"):
            return Answer(e.standing, "profile") if e.standing else None  # only what the person stated
        if has(r"school", r"university", r"college", r"institution") and not YES_NO_START.match(lab):
            return Answer(e.school, "profile", [e.school, e.school.replace("Institute of Technology", "Tech")])
        if has(r"\bdegree\b", r"level of education", r"highest education"):
            if has(r"discipline", r"field", r"major"):
                return Answer(e.major, "profile")
            return Answer(e.degree, "profile", [e.degree, *_degree_aliases(e.degree)])
        if has(r"major", r"discipline", r"field of study", r"area of study", r"concentration"):
            # Fallbacks are only broader categories that remain true (Computer Engineering ⊂ Engineering).
            broader = {"computer engineering": ["Computer Engineering", "Electrical and Computer Engineering",
                                                "Engineering"],
                       "computer science": ["Computer Science", "Computer and Information Science"],
                       "electrical engineering": ["Electrical Engineering", "Engineering"]}
            return Answer(e.major, "profile", [e.major, *broader.get(e.major.lower(), [])])
        if has(r"currently (enrolled|a student|pursuing)", r"are you a (current )?student", r"enrolled in"):
            return Answer("Yes", "profile", YES)
        if has(r"program type", r"current program", r"degree (type|level)", r"type of (degree|program)"):
            lvl = p.preferences.degree_level or e.degree
            return Answer(lvl, "profile", [lvl, *_degree_aliases(lvl), *_degree_aliases(e.degree)])
        if has(r"final internship", r"last internship before (you )?graduat"):
            years = [int(y) for t in p.preferences.target_terms for y in re.findall(r"\b(20\d\d)\b", t)]
            if years and e.grad_year and max(years) < int(e.grad_year):
                return _yn(False)  # this internship is at least a year before graduation
            return None
        if has(r"which terms?\b", r"terms?\(s\)", r"which (season|semester|session)", r"internship (term|season)",
               r"\btime ?frame\b.*\bintern", r"(looking|want|like|hoping) to intern\b"):
            terms = [t.split()[0] for t in p.preferences.target_terms] or ["Summer"]
            return Answer(terms if field_type == "checkbox_group" else terms[0], "profile",
                          [*p.preferences.target_terms, *terms])

        # --- availability outside the stated internship window (a full-time student until graduation)
        off = self._off_cycle(lab)
        if off is not None:
            return off

        # --- logistics
        if has(r"start date", r"available to start", r"earliest start", r"when can you start", r"availability"):
            return Answer(p.preferences.start_date, "profile") if p.preferences.start_date else None
        if has(r"how (did )?you (first )?(hear|heard|find|found|learn)", r"where did you (first )?(hear|find|learn|see)",
               r"source", r"referr(ed|al) (by|source)"):
            if (source or "").split(":")[0] in {"greenhouse", "lever", "ashby", "smartrecruiters", "workday"} and company:
                # Found on the employer's own careers board (sources are stored as "lever:<board>").
                company = company.title() if company.islower() else company
                return Answer(f"{company} Website", "profile",
                              [f"{company} Website", f"{company.title()} Website", "Company Website",
                               "Company Careers Page", "Careers Page", "Career Site", "Website", "Other"])
            return Answer(p.preferences.hear_about, "profile",
                          [p.preferences.hear_about, "Job Board", "Online Job Board", "Other", "Internet"])
        if has(r"(previously|ever) (been )?(employed|worked)", r"former employee", r"worked (for|at) .* before"):
            prev = any(company and x.company.lower() in company.lower() for x in p.experience)
            return Answer("Yes" if prev else "No", "rule", YES if prev else NO)
        if has(r"current(ly)? (location|city)", r"where are you (currently )?(located|based)", r"^location( \(city\))?$"):
            # Location pickers spell places differently ("Atlanta, GA" / "Atlanta, Georgia, United States").
            # Candidates always describe the same place as the answer itself.
            cur = p.personal.current_location
            if cur:
                city = cur.split(",")[0].strip()
                cands = [cur] + ([f"{city}, {addr.state}", f"{city}, {addr.state}, {addr.country}", city]
                                 if addr.state and re.search(rf"\b({re.escape(addr.state_abbr)}|{re.escape(addr.state)})\b", cur)
                                 else [city])
            else:
                cands = [c for c in (f"{addr.city}, {addr.state}", f"{addr.city}, {addr.state}, {addr.country}",
                                     f"{addr.city}, {addr.state_abbr}", addr.city) if addr.city]
            return Answer(cur or f"{addr.city}, {addr.state_abbr}", "profile", cands)

        # --- address
        if has(r"address line 2", r"apt", r"suite"):
            return None
        if has(r"^(physical|home|mailing|residential|permanent|current|full) address$") and addr.street and addr.city:
            # One box for the whole address: the street line alone would leave out the city, state and ZIP.
            region = " ".join(x for x in (addr.state_abbr or addr.state, addr.zip) if x)
            return Answer(", ".join(x for x in (addr.street, addr.city, region) if x), "profile")
        if has(r"street", r"address( line)? ?1?$", r"^address"):
            return Answer(addr.street, "profile") if addr.street else None
        if has(r"\bcity\b"):
            return Answer(addr.city, "profile") if addr.city else None
        if has(r"\bstate\b", r"province", r"region"):
            return Answer(addr.state, "profile", [addr.state, addr.state_abbr]) if addr.state else None
        if has(r"zip", r"postal"):
            return Answer(addr.zip, "profile") if addr.zip else None
        if has(r"country"):
            return Answer(addr.country, "profile", [addr.country, "United States of America", "USA", "US"])
        return None


def choose_option(options: list[str], answer: Answer | str) -> str | None:
    """Pick the dropdown/radio option that best expresses `answer`."""
    m = match_option(options, answer)
    return m[0] if m else None


def match_option(options: list[str], answer: Answer | str) -> tuple[str, Fit, float] | None:
    """The option that best expresses `answer`, how it matched (exact | contained | similar | first of several that
    contain it) and how alike the two are."""
    if isinstance(answer, str):
        answer = Answer(answer, "rule")
    opts = [o for o in options if o and o.strip() and not re.match(r"(?i)^(select|choose|--|please select)", o.strip())]
    if not opts:
        return None
    wanted = [answer.value] if isinstance(answer.value, str) else list(answer.value)
    wanted += answer.candidates or []

    def n(s: str) -> str:
        return " ".join(re.sub(r"[^a-z0-9 ]", " ", s.lower()).split())

    for w in wanted:  # exact
        for o in opts:
            if n(o) == n(w):
                return o, "exact", 1.0
    for w in wanted:  # yes/no prefix
        nw = n(w)
        if nw in {"yes", "no"}:
            hits = [o for o in opts if n(o).split()[:1] == [nw]]
            if len(hits) == 1:
                return hits[0], "contained", 1.0
            if hits:
                # Several qualified answers ("Yes, I already live nearby" / "Yes, I will relocate"): a bare Yes
                # cannot choose between them truthfully, so the caller reasons over the options instead.
                return None
    for w in wanted:  # containment
        nw = n(w)
        if len(nw) < 3:
            continue
        inside = [o for o in opts if nw in n(o) or (len(n(o)) >= 4 and n(o) in nw)]
        if inside:
            o, no = inside[0], n(inside[0])
            if f" {nw} " not in f" {no} " and f" {no} " not in f" {nw} ":
                return o, "similar", similarity(o, w)   # part of a word only ("male" inside "female")
            return o, "contained" if len(inside) == 1 else "first", 1.0
    yn = {"yes", "no", "true", "false", "y", "n"}
    if all(n(w) in yn or n(w).split()[:1] in (["yes"], ["no"]) for w in wanted) and \
            not any(n(o).split()[:1] in (["yes"], ["no"]) or n(o) in yn for o in opts):
        return None  # a yes/no answer cannot be mapped onto a list of places, programs, etc.
    if sum(bool(re.fullmatch(r"[\d\s.,/+-]+", o.strip())) for o in opts) >= len(opts) / 2:
        return None  # years, counts, ranges: only an exact/containment match is acceptable
    best, best_s = None, 0.0
    for o in opts:
        s = max(similarity(o, w) for w in wanted)
        if s > best_s:
            best, best_s = o, s
    return (best, "similar", best_s) if best is not None and best_s >= 0.45 else None

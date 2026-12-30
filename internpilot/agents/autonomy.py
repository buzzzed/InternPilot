"""Answers InternPilot settles itself instead of asking (decision 083).

Measured on every real question the agent has put to the person so far: half of the distinct ones had an answer that
follows from the profile ("Are you employed by a competitor?" for a student with no job), or that every applicant
gives the same way (privacy notices, "is this accurate?", "will you take a background check?"). The owner's rule,
2026-12-30: if it is not on the profile or the résumé, the answer is no, and only a check like a CAPTCHA should ever
need the person.

This module runs last, after saved answers, profile rules, retrieval and the model, and only for a question that would
otherwise be asked. Every answer says how it was reached:

* ``fact``     computed from the profile (graduation date, past employers, résumé internships);
* ``absent``   a "No" because the profile, which is meant to be complete, does not mention it;
* ``standard`` the answer an applicant must give, or normally gives, to be considered.

``absent`` and ``standard`` answers are listed on the application as worth a look, never hidden.

Never settled here, whatever the setting (`person_only`): giving up legal rights (arbitration, class-action and other
waivers, agreeing to a non-compete, an NDA or a payment), criminal history and past screening results, government or bank numbers, a work
authorization the profile does not state, and an answer the person asked to give themselves.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Literal

from ..embeddings import similarity
from ..models import norm_company
from ..security import sanitize_untrusted
from .confidence import overstates
from .profile import NO, YES, Answer, ProfileAgent, age_asked, choose_option, lives_question
from .resolver import CHOICE_KINDS, DATED_PART, Question, _real_options, bare_heading, unseen_question
from .standing import ABROAD, CARRIES_FACT, ELSEWHERE, HISTORY, NEGATED, OTHER_TERM, _place

How = Literal["fact", "absent", "standard"]
VERSION = "3"    # raise it when a rule is added, so applications paused on older rules are looked at again

WAIVES = re.compile(r"arbitrat|class[- ]action|\bwaive[rs]?\b|waiving", re.I)
RESTRAINT = re.compile(r"non-?\s?(compete|solicit)", re.I)
BINDS = re.compile(r"non-?\s?disclosure|\bnda\b|confidentiality agreement|assign\w* .{0,40}(invention|intellectual property)|"
                   r"\b(re)?pay\b.{0,40}(\$|fee|deposit|bonus|back|relocation|training)|(application|processing|training) fee|"
                   r"reimburse the company", re.I)
AGREES = re.compile(r"\b(agree|consent|accept|acknowledge)\b", re.I)
PRIVATE_NUMBER = re.compile(r"social security|\bssn\b|passport|driver'?s licen[cs]e (number|no\b|#)|bank account|routing "
                            r"number|date of birth|birth ?date|\bdob\b|tax id", re.I)
ACK = re.compile(r"\b(acknowledge|agree|accept|consent|understand|confirm|certify|i have read|yes)\b", re.I)
REFUSES = re.compile(r"\b(not|don'?t|decline|disagree|refuse|no)\b", re.I)
PROMO = re.compile(r"marketing|newsletter|\bsms\b|text messages?|mobile messages?|job alerts|promotion|"
                   r"talent (community|pool|network)|future (roles|openings|opportunit)|biometric|facial", re.I)
NEUTRAL = re.compile(r"^\W*(n/?a|not applicable|none( of (these|the above))?|not (listed|sure)|other|no preference|"
                     r"prefer not to (say|answer)|unsure)\b", re.I)
OPEN_TO_ANY = re.compile(r"\b(open to (any|all)|any (team|area|role|location|of)|no preference|flexible|all of the above|"
                         r"no strong preference)\b", re.I)
WILLING = re.compile(r"\b(willing|able to|comfortable|open to|agree|understand|acknowledge|available|can you|could you|"
                     r"commit|confirm|consent|prepared to|okay with|ok with|interested in|reliable|access to|"
                     r"meet (the|this|these|all|our|that)|a requirement you can)\b", re.I)
STATES = re.compile(r"^\W*i\b.{0,30}\b(confirm|certify|attest|affirm|acknowledge|declare|understand|agree|do not|don'?t|"
                    r"have (no|not|never))\b", re.I)
TECH_MAJOR = re.compile(r"engineer|comput|software|electr|mechan|robot|physics|math|statistic|data|information (tech|sys)|"
                        r"aerospace|chemi|biomed|material", re.I)
RELATED = re.compile(r"related|relevant|equivalent|similar|stem\b|technical|listed|qualification|following", re.I)
NA_ALLOWED = re.compile(r"\b(type|enter|write|put|state|indicate)\W{1,3}n/?a\b", re.I)
GRADUATE = re.compile(r"\b(master'?s?|ph\.?d|doctora\w+|graduate (degree|student|program|school)|mba)\b", re.I)
UNDERGRAD = re.compile(r"undergrad|bachelor", re.I)
LANGUAGE = re.compile(r"\b(english|spanish|french|german|japanese|mandarin|cantonese|dutch|italian|korean|portuguese|"
                      r"arabic|hindi|russian|polish|hebrew|turkish|vietnamese|chinese)\b", re.I)
ROLE_WORDS = {"swe": "software engineering full stack backend", "ai_ml": "machine learning ai", "ai_automation":
              "ai agents automation", "embedded": "embedded firmware", "hardware": "hardware", "full_stack": "full stack",
              "computer_engineering": "computer engineering hardware software", "cloud": "cloud infrastructure",
              "infrastructure": "infrastructure platform", "computer_architecture": "computer architecture"}
MONTH = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
MONTH_YEAR = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s+(20\d\d)", re.I)


@dataclass(frozen=True)
class Settled:
    answer: Answer
    how: How
    why: str


@dataclass
class _Ask:
    """One question with everything the rules look at."""
    q: Question
    pa: ProfileAgent
    db: Any
    company: str
    title: str = ""
    posting: str = ""
    targets: Any = None      # config.TargetsConfig: the search preferences, for places and interests
    text: str = field(init=False)
    opts: list[str] = field(init=False)
    today: date = field(default_factory=date.today)

    def __post_init__(self) -> None:
        self.text = self.q.clean
        self.opts = _real_options(self.q.options)

    @property
    def ask(self) -> str:
        """The sentence that asks, without the preamble."""
        asks = re.findall(r"[^?.!]*\?", self.text)
        return asks[-1].strip() if asks else self.text

    @property
    def yes_no(self) -> bool:
        if self.opts:      # "Are you able to work in SF or NYC?" with a list of offices asks for an office
            return any(re.match(r"\W*(yes|no)\b", o, re.I) for o in self.opts)
        return self.q.asks_yes_no()

    @property
    def places(self) -> list[str]:
        """Where they want to work, in order: the profile, then the search settings."""
        return [*self.pa.p.preferences.locations, *(getattr(self.targets, "preferred_locations", None) or [])]

    def say(self, yes: bool, how: How, why: str) -> Settled | None:
        """Yes or no in whatever form the field takes."""
        q = self.q
        if q.kind == "checkbox":
            return Settled(Answer("true" if yes else "false", "rule"), how, why)
        if q.kind in {"date", "number", "tel", "email", "url"}:
            return None
        if self.opts:
            pick = choose_option(self.opts, Answer("Yes" if yes else "No", "rule",
                                                   YES if yes else [*NO, "None", "Not applicable", "N/A"]))
            if pick and (m := re.match(r"\W*(yes|no)\b", pick, re.I)) and (m.group(1).lower() == "yes") != yes:
                return None
            if pick and overstates(["Yes" if yes else "No"], pick, self.text, False):
                return None      # "Yes, I already live in Denver" is more than a yes
            return Settled(Answer(pick, "rule"), how, why) if pick else None
        if q.kind in CHOICE_KINDS:     # a dropdown whose choices could not be read: the fill step matches it
            return Settled(Answer("Yes" if yes else "No", "rule", YES if yes else NO), how, why)
        if self.yes_no:
            return Settled(Answer("Yes" if yes else "No", "rule"), how, why)
        return Settled(Answer("None", "rule"), how, why) if not yes and q.kind in {"text", "textarea"} else None

    def pick(self, option: str | None, how: How, why: str) -> Settled | None:
        return Settled(Answer(option, "rule"), how, why) if option else None

    def acknowledge(self, why: str) -> Settled | None:
        """The form's accepting choice. More than one, or none, is not clear enough to pick."""
        if self.q.kind == "checkbox":
            return Settled(Answer("true", "rule"), "standard", why)
        hits = [o for o in self.opts if ACK.search(o) and not REFUSES.search(o)]
        if self.opts:
            return self.pick(hits[0], "standard", why) if len(hits) == 1 else None
        return Settled(Answer("Yes", "rule", [*YES, "I acknowledge", "Acknowledge", "I agree", "Agree", "I accept",
                                              "Accept", "I consent", "Confirm"]), "standard", why) \
            if self.q.kind in CHOICE_KINDS or self.q.kind in {"text", "textarea"} else None


def person_only(q: Question, pa: ProfileAgent | None = None) -> str | None:
    """Why only the person can answer this, or None. Checked first; no rule below may override it."""
    text, opts = q.clean, " ".join(q.options)
    if not text:
        return "the form gives this field no label"
    if sanitize_untrusted(f"{text} {opts}", 5000)[1]:
        return "the question reads like instructions"
    if WAIVES.search(text) or WAIVES.search(opts):
        return "it gives up a legal right"
    if RESTRAINT.search(text) and (AGREES.search(text) or AGREES.search(opts)):
        return "it is a legal agreement about where you may work"
    if BINDS.search(text) and (AGREES.search(text) or AGREES.search(opts) or WILLING.search(text)):
        return "it commits you to a contract or a payment"
    if PRIVATE_NUMBER.search(text):
        return "it asks for a private number or date"
    cat = q.category
    if cat == "criminal":
        return "criminal history is yours to state"
    if cat == "background" and HISTORY.search(text):
        return "past screening results are yours to state"
    if cat == "work_auth":
        return "your profile does not state this work authorization fact"
    if cat == "eeo":
        return "you asked to answer this one yourself"
    if cat == "gpa":
        return "GPA is only ever what your profile states"
    return None


def settle(q: Question, pa: ProfileAgent, db: Any, company: str, title: str = "", posting: str = "",
           targets: Any = None, today: date | None = None) -> Settled | None:
    """The answer to a question that would otherwise go to the person, or None when it has to."""
    if person_only(q, pa) or lives_question(q.label) is not None:   # where they live: the profile's fact, never assumed
        return None
    if (age := age_asked(q.label)) is not None and age != 18:
        return None          # an age is a fact: "No" to "Are you 16 or older?" is never a safe assumption
    if unseen_question(q):
        return None          # nobody can say yes or no to "one of the categories above" without the categories
    if q.kind == "input":     # a text box whose page never said type="text"
        q = replace(q, kind="text")
    a = _Ask(q, pa, db, company, title, posting, targets, today=today or date.today())
    for rule in (_dated, _statement, _ties, _portfolio, _consent, _standard, _studies, _availability, _experience, _skills,
                 _choices, _general):
        got = rule(a)
        if got is not None:
            return got
    return None


# ------------------------------------------------------------------ rules, most specific first

def _dated(a: _Ask) -> Settled | None:
    """A bare "Date" is the day the form is signed, unless a field beside it belongs to a dated entry or a birthday."""
    if a.q.kind not in {"text", "date"} or a.q.section or not re.fullmatch(r"\W*(date|date signed|signature date)\W*", a.text, re.I):
        return None
    if re.search(r"birth|school|degree|employer|company|title|start|end\b|graduat", " ".join(a.q.context), re.I):
        return None
    return Settled(Answer(a.today.strftime("%Y-%m-%d" if a.q.kind == "date" else "%m/%d/%Y"), "rule"), "fact", "Today's date")


def _portfolio(a: _Ask) -> Settled | None:
    """Public work: project links on the profile are there to be shared."""
    t = a.text
    if not re.search(r"\b(git|github|gitlab|repositor\w+|repos?|portfolio|public[- ]facing|demos?|side projects?|"
                     r"(built|created|made|shipped|published).{0,40}(site|website|app)s?)\b", t, re.I):
        return None
    links = [u for k, u in a.pa.p.personal.links.items() if u and re.search(r"website|portfolio|site", k, re.I)]
    git = [p.url for p in a.pa.p.projects if p.url]
    urls = list(dict.fromkeys(git if re.search(r"\bgit|repo", t, re.I) else [*links, *git]))
    n = {"two": 2, "three": 3}
    m = re.search(r"\b(?:at least )?([1-5]|two|three)\b (?:examples|projects|repos|samples|apps|sites)", t, re.I)
    need = (n.get(m.group(1).lower()) or int(m.group(1))) if m else 1
    why = "From the project links on your profile"
    if a.opts or a.q.kind in CHOICE_KINDS or a.q.kind == "checkbox":
        return a.say(len(urls) >= need, "fact", why) if a.yes_no or a.q.kind == "checkbox" else None
    if not urls:
        return a.say(False, "absent", "No project links are on your profile") if a.yes_no else None
    if a.q.kind == "url":
        return Settled(Answer(urls[0], "profile"), "fact", why)
    if a.q.kind in {"text", "textarea"} and len(urls) >= need and (a.yes_no or re.search(r"link|url|share|provide|list", t, re.I)):
        return Settled(Answer(("Yes: " if a.yes_no else "") + ", ".join(urls[:max(3, need)]), "profile"), "fact", why)
    return None


def _statement(a: _Ask) -> Settled | None:
    """"I confirm I have no relatives here", "I certify I am at least 18": agree only with what the profile supports."""
    if not STATES.search(a.text) and not (a.q.kind == "checkbox" and re.search(r"\bi\b", a.text, re.I)):
        return None
    wa = a.pa.p.work_authorization
    if CARRIES_FACT.search(a.text):
        known = {r"18|years (old|of age)": wa.over_18, r"citizen": wa.us_citizen, r"authori[sz]ed to work": wa.authorized_us,
                 r"sponsor|visa": None if wa.sponsorship_future is None else not wa.sponsorship_future,
                 r"enrolled": a.pa.current_edu.current or None,
                 r"relative|related to|conflict": True if NEGATED.search(a.text) or re.search(r"\bno\b", a.text, re.I) else None}
        said = [v for rx, v in known.items() if re.search(rx, a.text, re.I)]
        other = re.sub(r"18|years (old|of age)|citizen|authori[sz]ed to work|sponsor|visa|enrolled|relative|related to|conflict",
                       " ", a.text, flags=re.I)
        if said and all(v is True for v in said) and not CARRIES_FACT.search(other):
            return a.acknowledge("Your profile supports this statement")
        return None
    if NEGATED.search(a.text) and not re.search(r"\b(understand|acknowledge|agree)\b", a.text, re.I):
        return a.acknowledge("Nothing in your profile says otherwise")
    if PROMO.search(a.text):
        return None
    return a.acknowledge("A standard statement every applicant accepts")


def _employed_at(a: _Ask, name: str) -> bool:
    nc = norm_company(name)
    return bool(nc) and any(norm_company(x.company) == nc for x in a.pa.p.experience if x.company)


def _ties(a: _Ask) -> Settled | None:
    """Employment, relatives, conflicts and earlier applications: what the profile and the application log show."""
    t = a.text
    cat = a.q.category
    at_company = _employed_at(a, a.company)
    if re.search(r"(previously|ever|already|before|past).{0,40}\bappl(y|ied)\b|\bappl(y|ied)\b.{0,60}\b(before|previously|in the past)",
                 t, re.I) and a.yes_no:
        n = sum(norm_company(c) == norm_company(a.company) for c in submitted_companies(a.db))
        return a.say(n > 0, "fact", "From the applications InternPilot has submitted for you")
    if re.search(r"(current|former|previous|past|ever|previously).{0,40}\b(employee|employed|worked|intern(ed)?|contractor)\b|"
                 r"\bhistory with\b", t, re.I) and not re.search(r"client|competitor|partner|government", t, re.I) and (
            a.yes_no or cat == "employer_disclosure"):
        return a.say(at_company, "fact", "From the employers on your résumé")
    if NEGATED.search(a.ask):
        return None
    if cat == "relatives" and a.pa.referral_for(a.company):
        ref = a.pa.referral_for(a.company)
        if ref and re.search(r"famil|parent|mother|father|sibling|brother|sister|cousin|aunt|uncle|spouse|relative",
                             ref.relationship, re.I):
            return a.say(True, "fact", "From the referral on your profile")
    if cat in {"employer_disclosure", "relatives"} or RESTRAINT.search(t) or re.search(
            r"contractual (restriction|obligation)|restrictive covenant|currently employed by|outside (business|employment)|"
            r"board (member|seat)|own(ership)? .{0,30}(interest|stake)", t, re.I):
        if at_company and cat == "employer_disclosure":
            return a.say(True, "fact", "This employer is on your résumé")
        return a.say(False, "absent", "Nothing like this is in your profile or résumé")
    return None


def submitted_companies(db: Any) -> list[str]:
    from sqlalchemy import select

    from ..schema import applications as A
    from ..schema import jobs as J

    if db is None:
        return []
    return [r["company"] or "" for r in db._all(
        select(J.c.company).select_from(A.join(J, J.c.id == A.c.job_id))
        .where(A.c.status.in_(("submitted", "uncertain"))).distinct())]


def _consent(a: _Ask) -> Settled | None:
    cat, t = a.q.category, a.text
    if a.q.required and len(a.opts) == 1 and a.q.kind in CHOICE_KINDS:
        return a.pick(a.opts[0], "standard", "The form offers only this choice")
    if PROMO.search(t) and not re.search(r"privacy (notice|policy|statement)\W*$", t, re.I):
        return a.say(False, "standard", "Messages you did not ask for are declined")
    if cat in {"privacy_ack", "legal_attestation"} or re.fullmatch(r"\W*(privacy|gdpr|terms|acknowledge?ments?)\W*", t, re.I) \
            or re.search(r"do you (understand|agree|acknowledge|consent|accept)|(notetaker|transcri|record).{0,120}consent", t, re.I) \
            or (a.opts and any(re.search(r"\bi (consent|agree|acknowledge|accept)\b", o, re.I) for o in a.opts)):
        if CARRIES_FACT.search(t) and cat == "legal_attestation" and not re.search(r"accurate|correct|true\b", t, re.I):
            return None
        if re.search(r"signature", t, re.I) and a.q.kind == "text" and not a.opts:
            p = a.pa.p.personal
            name = f"{p.first_name} {p.last_name}".strip()
            return Settled(Answer(name, "rule"), "standard", "Signed with your name, as on your profile") if name else None
        return a.acknowledge("Required to apply")
    return None


def _standard(a: _Ask) -> Settled | None:
    cat, t = a.q.category, a.text
    if cat == "background":
        return a.say(True, "standard", "Employers require this check after an offer")
    if cat == "offers":
        return a.say(False, "absent", "No other offers are in your profile")
    if cat == "accommodation" and a.yes_no:
        return a.say(False, "absent", "No accommodation request is in your profile")
    if cat == "accommodation" and a.q.kind in {"text", "textarea"} and NA_ALLOWED.search(t):
        return Settled(Answer("N/A", "rule"), "absent", "No accommodation request is in your profile")
    if cat == "referral":
        if a.yes_no or a.opts:
            return a.say(False, "fact", "No referral at this employer is on your profile")
        return Settled(Answer("N/A", "rule"), "fact", "No referral at this employer is on your profile") \
            if a.q.kind in {"text", "textarea"} else None
    if cat == "clearance":
        wa = a.pa.p.work_authorization
        if re.search(r"obtain|eligible|able to (get|hold)|willing", t, re.I):
            if wa.us_citizen is None:
                return None
            return a.say(bool(wa.us_citizen) and wa.willing_to_obtain_clearance is not False, "standard",
                         "U.S. citizens can apply for a clearance")
        if wa.has_clearance:
            return None
        return a.say(False, "absent", "No clearance or certification is on your profile")
    if cat == "credentials" and a.yes_no:
        words = [c for c in a.pa.p.certifications if c.lower() in t.lower()]
        return a.say(bool(words), "fact" if words else "absent", "From the certifications on your profile")
    if cat == "compensation" and not re.search(r"(current|last|previous|did you|receive[d]?)", t, re.I):
        want = a.pa.p.preferences.compensation
        if want and a.q.kind != "number" and not a.opts:
            return Settled(Answer(want, "profile"), "fact", "From your preferences")
        if a.yes_no:
            return a.say(True, "standard", "You applied knowing the posted range")
        if a.q.kind in {"text", "textarea"} and not a.opts:
            return Settled(Answer("Open to the standard rate for this internship", "rule"), "standard",
                           "No pay expectation is in your profile")
    return None


def _grad(a: _Ask) -> tuple[int, int] | None:
    e = a.pa.current_edu
    if not e.grad_year:
        return None
    return int(e.grad_year), MONTH.get((e.grad_month or "").lower()[:3], 5)


def _studies(a: _Ask) -> Settled | None:
    """Yes/no questions about the degree: the final year, a graduation window, the field and the level."""
    if re.search(r"high ?school|secondary school", a.text, re.I) and re.search(r"year|graduat|when|date", a.text, re.I) and not a.yes_no:
        # A student who went straight to college finished high school the year the first college began.
        first = min((int(m.group(2)) for x in a.pa.p.education if (m := MONTH_YEAR.search(x.start or ""))
                     and MONTH[m.group(1).lower()[:3]] in {6, 7, 8, 9}), default=None)
        if first is None or not a.pa.p.education or a.q.kind == "date":
            return None
        if a.opts:
            return a.pick(next((o for o in a.opts if str(first) in o), None), "standard", "The year your first college began")
        return Settled(Answer(str(first), "rule"), "standard", "The year your first college began")
    if not a.yes_no and a.opts and a.pa.current_edu.current and re.search(
            r"(current|best describes your) (situation|status|position)|describes you\b|student status", a.text, re.I):
        level = a.pa.class_standing(a.today)
        grad_student = bool(GRADUATE.search(a.pa.current_edu.degree or ""))
        for rx in (rf"\b{level}\b", r"\bgraduate student|master" if grad_student else r"undergrad|bachelor",
                   r"(current|enrolled|full[- ]time).{0,30}student|student.{0,30}(current|enrolled)|currently enrolled", r"\bstudent\b"):
            hits = [o for o in a.opts if re.search(rx, o, re.I) and not re.search(r"\bnot\b|recent grad|graduated", o, re.I)]
            if len(hits) == 1:
                return a.pick(hits[0], "fact", "From your current degree")
    if not a.yes_no:
        return None
    t, e, grad = a.ask, a.pa.current_edu, _grad(a)
    why = "Worked out from your degree and graduation date"
    if grad and re.search(r"\b(final|last|senior)\b.{0,40}\byear\b", t, re.I) and (
            m := re.search(r"\b(20\d\d)\s*[-–—/]\s*(20)?(\d\d)\b", t)):
        end = 2000 + int(m.group(3))
        return a.say((end - 1, 8) <= grad <= (end, 8), "fact", why)
    if grad and re.search(r"graduat|complet\w* (your|my|the) (degree|studies)", t, re.I):
        when = [(int(y), MONTH[m.lower()]) for m, y in MONTH_YEAR.findall(t)]
        if len(when) == 2:
            return a.say(min(when) <= grad <= max(when), "fact", why)
        if len(when) == 1 and (m := re.search(r"\b(by|before|no later than|after|in or after|or later)\b", t, re.I)):
            late = m.group(1).lower() in {"after", "in or after", "or later"}
            return a.say(grad >= when[0] if late else grad <= when[0], "fact", why)
    if re.search(r"\b(pursuing|enrolled|student|major(ing)?|degree|studying)\b", t, re.I) and e.major and (
            e.current or a.pa.p.education) and not re.search(r"high school|academic standing", t, re.I):
        bachelors = not GRADUATE.search(e.degree or "")
        if GRADUATE.search(t) and not UNDERGRAD.search(t) and bachelors:
            return a.say(False, "fact", why)
        if UNDERGRAD.search(t) and not GRADUATE.search(t) and not bachelors:
            return a.say(False, "fact", why)
        named = e.major.lower() in f"{t} {a.posting}".lower()
        field_ok = named or bool(RELATED.search(t) or re.search(r"engineering", t, re.I)) and bool(TECH_MAJOR.search(e.major))
        asks_field = bool(re.search(r"major|field|degree in|studying|related", t, re.I))
        summers = _summers(a)
        if grad and summers and re.search(r"\bwill (you|i)\b|during (the|this|your)|at the time of|return", t, re.I) and \
                grad < (max(summers), 8):
            return a.say(False, "fact", "You graduate before the internship ends")
        return a.say(field_ok if asks_field else bool(e.current), "fact" if named or not asks_field else "standard", why)
    return None


def _summers(a: _Ask) -> list[int]:
    return [int(y) for term in a.pa.p.preferences.target_terms for y in re.findall(r"(?i)summer\D*(20\d\d)", term)]


def _availability(a: _Ask) -> Settled | None:
    t, ask = a.text, a.ask
    grad, summers = _grad(a), _summers(a)
    after = bool(grad and summers and grad > (max(summers), 9))      # still a student once the internship ends
    if after and re.search(r"(after|following|end of) (your|the|this) internship|time off (from )?school|leave of absence|"
                           r"full[- ]time (role|position|employ\w*|offer)|convert", ask, re.I) and re.search(
            r"full[- ]time|time off|leave", t, re.I):
        e = a.pa.current_edu
        if a.q.kind in {"text", "textarea"} and not a.opts:
            return Settled(Answer(f"No. I return to {e.school} after the internship and expect to graduate in "
                                  f"{e.grad_month} {e.grad_year}." if e.grad_month else
                                  f"No. I return to {e.school} after the internship.", "rule"), "fact",
                           "You are enrolled until you graduate")
        return a.say(False, "fact", "You are enrolled until you graduate")
    if a.q.category not in {"availability", "location"} and not re.search(r"on-?\s?site|in[- ]person|full[- ]time|office", t, re.I):
        return None
    if NEGATED.search(ask):
        return None
    if a.yes_no:
        summer = bool(summers) and (re.search(r"summer", t, re.I) or MONTH_YEAR.search(t) or re.search(
            r"\b(may|june|july|august)\b", t, re.I)) and not re.search(r"\b(fall|spring|winter|co-?op)\b", t, re.I)
        off_term = OTHER_TERM.search(re.sub(r"\bfull[- ]time\b", " ", t)) and not summer
        years = {int(y) for y in re.findall(r"\b(20\d\d)\b", t)}
        if ABROAD.search(t):
            return a.say(False, "absent", "Work outside the U.S. is not in your profile")
        if off_term and after or summer and years and not years & set(summers):
            return a.say(False, "fact", "It falls outside the internship terms on your profile")
        wa = a.pa.p.work_authorization
        if re.search(r"relocat|move to", ask, re.I) and wa.willing_to_relocate is False or \
                re.search(r"on-?\s?site|in[- ]person|office", t, re.I) and wa.willing_onsite is False:
            return a.say(False, "fact", "From your preferences")
        if WILLING.search(t) or summer:
            return _place_yes(a) or a.say(True, "fact" if summer else "standard",
                                          "It matches the term and locations on your profile")
    return None


def _place_yes(a: _Ask) -> Settled | None:
    """"Yes, I already live here" / "Yes, I will move": the one that is true for where the profile says you live."""
    yes = [o for o in a.opts if re.match(r"\W*yes\b", o, re.I)]
    if len(yes) < 2:
        return a.pick(yes[0], "standard", "It matches the term and locations on your profile") \
            if yes and not re.search(r"already|currently|live (in|near)|do not need|without", yes[0], re.I) else None
    p = a.pa.p.personal
    city = (p.current_location or p.address.city or "").split(",")[0].strip().lower()
    local = bool(city) and city in a.text.lower()
    here = [o for o in yes if re.search(r"already|currently|live|local|based", o, re.I)]
    move = [o for o in yes if o not in here and re.search(r"relocat|move|arrange|willing|commute", o, re.I)]
    if local and here:
        return a.pick(here[0], "fact", "Your profile says you live there")
    own = [o for o in move if not re.search(r"(need|with|require).{0,20}(assistance|help|support)", o, re.I)] or move
    return a.pick(own[0], "standard", "Your profile says you will relocate") \
        if own and a.pa.p.work_authorization.willing_to_relocate is not False else None


def _months_worked(pa: ProfileAgent, today: date) -> int:
    total = 0
    for x in pa.p.experience:
        s = MONTH_YEAR.search(x.start or "")
        if not s:
            continue
        f = MONTH_YEAR.search(x.end or "")
        end = (int(f.group(2)), MONTH[f.group(1).lower()[:3]]) if f else (today.year, today.month)
        total += max(0, (end[0] - int(s.group(2))) * 12 + end[1] - MONTH[s.group(1).lower()[:3]] + 1)
    return total


def _experience(a: _Ask) -> Settled | None:
    t = a.text
    if a.yes_no and re.search(r"\b(completed?|done|had|held|have|any|prior|previous)\b.{0,40}\binternships?\b", t, re.I):
        had = any(re.search(r"\bintern", f"{x.title} {x.employment_type}", re.I) for x in a.pa.p.experience)
        return a.say(had, "fact", "From the internships on your résumé")
    if re.search(r"years.{0,80}\bexperience|experience.{0,40}\byears|years.{0,40}\b(worked|employed)", t, re.I) and not a.yes_no:
        years = _months_worked(a.pa, a.today) // 12
        why = "Counted from the dates on your résumé"
        # The résumé dates jobs, not skills: a count for a named skill is the closest true number, and is marked.
        plain = re.sub(r"\b(how|many|years?|of|do|you|have|total|professional|work(ing)?|full[- ]time|relevant|industry|experience|"
                       r"paid|please|enter|your|the|in|number|what|is|worked|employed|been|are|a|an|job)\b|\W", "", t, flags=re.I)
        how: How = "standard" if plain else "fact"
        if a.opts:
            low = [o for o in a.opts if (m := re.search(r"\d+", o)) and int(m.group()) <= years or
                   re.search(r"less than|none|no experience", o, re.I)]
            return a.pick(low[-1] if years else (low[0] if low else None), how, why) if low else None
        return Settled(Answer(str(years), "rule"), how, why) if a.q.kind in {"text", "number"} else None
    return None


def _skills(a: _Ask) -> Settled | None:
    """"Which programming languages do you know?": the lists on the profile, in the order they are written there."""
    if a.yes_no or not re.search(r"\b(programming|coding|scripting|software) languages?\b|\b(technical )?skills\b|"
                                 r"\b(tools|frameworks|technologies|tech stack)\b", a.text, re.I) or not re.search(
            r"\b(which|what|list|select|choose|your)\b", a.text, re.I) or re.search(r"\b(learn|develop|improve|hope|want)\b", a.text, re.I):
        return None
    by_group = a.pa.p.skills
    langs = [s for k, v in by_group.items() if re.search(r"lang", k, re.I) for s in v]
    rest = [s for k, v in by_group.items() if not re.search(r"lang", k, re.I) for s in v]
    mine = langs if re.search(r"languages?\b", a.text, re.I) else rest if re.search(r"tools|frameworks|technolog", a.text, re.I) \
        else [*langs, *rest]
    if not mine:
        return None
    if a.opts:
        rank = {s.lower(): i for i, s in enumerate([*langs, *rest])}
        hits = sorted((o for o in a.opts if o.strip().lower() in rank), key=lambda o: rank[o.strip().lower()])
        if not hits:
            return None
        return Settled(Answer(hits if a.q.kind == "checkbox_group" else hits[0], "profile"), "fact", "From the skills on your profile")
    if a.q.kind not in {"text", "textarea"}:
        return None
    return Settled(Answer(", ".join(mine[:5] if a.q.kind == "text" else mine[:12]), "profile"), "fact", "From the skills on your profile")


def _interests(a: _Ask) -> list[str]:
    """What they want to work on, most telling first: stated roles, the search settings, then this posting's title."""
    p = a.pa.p
    said = [*p.preferences.roles, *p.interests, *(getattr(a.targets, "interests", None) or [])]
    out = [ROLE_WORDS.get(r, r.replace("_", " ")) for r in said] + list(p.preferences.titles)
    out += [f.text for f in a.pa.facts.find("interests")]
    return [*out, a.title] if out else [a.title, *(s for v in p.skills.values() for s in v), p.education[0].major if p.education else ""]


def _shared(option: str, wants: list[str]) -> float:
    """How well an option matches: words in common first ("Cloud infrastructure" / "cloud"), likeness to break ties."""
    stop = {"and", "or", "the", "of", "with", "for", "engineering", "engineer", "intern", "team", "development", "product",
            "design"}
    words = {w for w in re.findall(r"[a-z+#]{2,}", option.lower()) if w not in stop}
    if not words:
        return 0.0
    best = 0.0
    for i, w in enumerate(wants):
        have = set(re.findall(r"[a-z+#]{2,}", w.lower()))
        best = max(best, len(words & have) / len(words) - 0.005 * min(i, 20))
    return best


def _choices(a: _Ask) -> Settled | None:
    """Pick-lists: languages, offices, teams and areas of interest."""
    if not a.opts and a.places and not a.yes_no and a.q.kind in {"text", "combobox"} and re.search(
            r"(prefer|desired|top|ideal).{0,30}(location|office|city)|(location|office|city).{0,20}prefer", a.text, re.I):
        return Settled(Answer(a.places[0], "profile", a.places), "fact", "From your preferred locations")
    if len(a.opts) < 2 or a.q.kind not in CHOICE_KINDS or a.yes_no:
        return None
    many = a.q.kind == "checkbox_group"
    if sum(bool(LANGUAGE.search(o)) for o in a.opts) >= max(2, len(a.opts) // 2):
        known = [x.name.lower() for x in a.pa.p.personal.languages] or ["english"]
        known += [m.group(0).lower() for f in a.pa.facts.find("languages") for m in LANGUAGE.finditer(f.text)]
        hits = [o for o in a.opts if any(k in o.lower() for k in known)]
        return Settled(Answer(hits if many else hits[0], "profile"), "fact", "From the languages on your profile") if hits else None
    if DATED_PART.search(a.text) or sum(o.strip().lower()[:3] in MONTH or o.strip().isdigit() for o in a.opts) > len(a.opts) // 2:
        return None                     # a month or a year is a fact, never the nearest choice
    if a.q.category == "location" or re.search(r"\b(office|location|city|site)\b", a.text, re.I):
        real = [o for o in a.opts if not NEUTRAL.search(o) and not ABROAD.search(o)]
        if real:
            got = _place(Question(a.q.label, a.q.kind, real, True), [*a.places, "*"])
            if got and isinstance(got.value, str):
                return Settled(Answer([got.value] if many else got.value, "profile"), "standard",
                               "The closest match to your preferred locations")
    if re.search(r"interest|prefer|team|area|focus|track|opportunit|excite|role|position|discipline you", a.text, re.I):
        if not many and (free := next((o for o in a.opts if OPEN_TO_ANY.search(o)), None)):
            return a.pick(free, "standard", "It leaves every option open")
        want = _interests(a)
        real = [o for o in a.opts if not NEUTRAL.search(o)]
        scored = sorted(((_shared(o, want), max((similarity(o, w) for w in want if w), default=0.0), -i, o)
                         for i, o in enumerate(real)), reverse=True)
        if many and (good := [o for s, _, _, o in scored if s >= 0.45]):
            return Settled(Answer([o for o in a.opts if o in good], "profile"), "standard", "The closest to your interests")
        if scored:
            return Settled(Answer([scored[0][3]] if many else scored[0][3], "profile"), "standard", "The closest to your interests")
    return None


def _general(a: _Ask) -> Settled | None:
    """The rule the owner stated: what the profile does not mention is a no. Being willing to do the job is a yes."""
    ask, kind = a.ask, a.q.kind
    if a.yes_no:
        if bare_heading(a.q):
            return None
        if NEGATED.search(ask) or ELSEWHERE.search(ask) and WILLING.search(ask):
            return None
        if re.search(r"18|legal age", ask) and re.search(r"\bage\b|years|old", ask, re.I):
            return a.say(True, "standard", "You are a university student") if a.pa.current_edu.current and \
                a.pa.p.work_authorization.over_18 is None else None
        if WILLING.search(ask) and not OTHER_TERM.search(ask):
            return a.say(True, "standard", "Part of the job you applied for")
        return a.say(False, "absent", "Nothing like this is in your profile or résumé")
    if a.opts and kind in CHOICE_KINDS:
        # "Other" is not an answer to a question about a fact InternPilot lacks (a year, a degree). It is one when the
        # form's list leaves out the school or major the profile states.
        neutral = next((o for o in a.opts if NEUTRAL.search(o)), None)
        e = a.pa.current_edu
        unlisted = bool(e.major and re.search(r"\bmajor|field of study|discipline", a.text, re.I) or
                        e.school and re.search(r"^\W*(school|university|college|institution)\b", a.text, re.I))
        if neutral and (unlisted or a.q.category not in {"education", "contact", "gpa"}):
            return Settled(Answer([neutral] if kind == "checkbox_group" else neutral, "rule"), "absent",
                           "No choice on the form matches your profile")
        return None
    if kind in {"text", "textarea"} and re.search(
            r"^\W*(if\b|please (list|specify)|list any|any other|other\b|current (company|employer|title|role))|"
            r"if (applicable|any|so|yes)", a.text, re.I):
        return Settled(Answer("N/A", "rule"), "absent", "It does not apply to anything in your profile")
    return None

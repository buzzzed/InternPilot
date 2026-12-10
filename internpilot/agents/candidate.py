"""Candidate knowledge base: every fact the agent may state about the applicant, each with its source.

Built once per process from three local, git-ignored inputs and shared by every application worker through
`ProfileAgent.kb`:

* ``data/profile.yaml`` - the structured profile. Education, experience, projects, skills and dates mirror the
  resume (``data/resume.pdf``), so those facts carry the source ``resume``; contact details, work authorization and
  preferences the applicant entered carry ``profile``.
* ``data/candidate.yaml`` - facts the applicant stated directly (spoken languages, GPA status at a new school,
  career interests, availability, hobbies...), each with its own source and date.
* the verified-answer store (``kb_answers``), which the resolver consults separately.

A few facts are logical inferences from the resume (no current employer because the most recent position ended;
returning to school after the internship because graduation is later). They are marked ``(inferred)`` so a
reader, and the model, can tell them apart from stated facts.

Nothing here is ever sent anywhere except inside a prompt to the configured LLM provider; ``snapshot`` writes a
readable copy to ``data/candidate_kb.json`` so you can audit exactly what the agent believes.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from .profile import CandidateProfile


@dataclass(frozen=True)
class Fact:
    id: str
    topic: str
    text: str
    source: str


class StatedFact(BaseModel):
    topic: str
    text: str
    source: str = "user"


class CandidateFacts(BaseModel):
    """`data/candidate.yaml`: facts stated by the applicant that the resume does not cover."""
    facts: list[StatedFact] = Field(default_factory=list)
    hobbies: list[str] = Field(default_factory=list)
    hobbies_source: str = "resume"
    # Which experience to lead with in written answers, by kind of role (hardware, ai, data, software, default)
    # plus `teamwork`. A writing hint only: every claim must still come from the facts above.
    evidence: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path | None) -> CandidateFacts:
        if path and Path(path).exists():
            return cls.model_validate(yaml.safe_load(Path(path).read_text()) or {})
        return cls()

    def get(self, topic: str) -> StatedFact | None:
        return next((f for f in self.facts if f.topic == topic), None)


_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"], start=1)}


def _ym(s: str) -> tuple[int, int] | None:
    m = re.match(r"\s*([A-Za-z]{3})[a-z]*\.?\s+(\d{4})", s or "")
    return (int(m.group(2)), _MONTHS.get(m.group(1).lower(), 1)) if m else None


class CandidateKB:
    def __init__(self, profile: CandidateProfile, stated: CandidateFacts | None = None, today: date | None = None):
        self.p = profile
        self.stated = stated or CandidateFacts()
        self.today = today or date.today()
        self.facts = self._build()
        self._by_id = {f.id: f for f in self.facts}

    # ------------------------------------------------------------ building
    def _build(self) -> list[Fact]:
        p, st = self.p, self.stated
        out: list[Fact] = []

        def add(topic: str, text: str, source: str) -> None:
            out.append(Fact(f"F{len(out) + 1}", topic, text, source))

        per = p.personal
        add("identity.name", f"Name: {per.first_name} {per.last_name}"
            + (f" (goes by {per.preferred_name})" if per.preferred_name and per.preferred_name != per.first_name
               else ""), "resume")
        loc = per.current_location or ", ".join(x for x in (per.address.city, per.address.state_abbr) if x)
        if loc:
            add("contact.location", f"Lives in {loc}, {per.address.country}", "resume")
        links = ", ".join(f"{k}: {v}" for k, v in per.links.items() if v)
        if links:
            add("contact.links", f"Profiles: {links}", "resume")

        cur = next((e for e in p.education if e.current), p.education[0] if p.education else None)
        for e in p.education:
            is_cur = e is cur
            gpa_text = ""
            if e.gpa:
                gpa_text = f" GPA at {e.school}: {e.gpa}" + (" / 4.00" if re.fullmatch(r"\d\.\d+", e.gpa) else "") + "."
            notes = "; ".join(e.notes)
            dates = f"{e.start} - {'expected ' if is_cur else ''}{e.end}".strip(" -")
            add("education.current" if is_cur else "education.previous",
                f"{'Current' if is_cur else 'Previous'} university: {e.school}. Degree: {e.degree} in {e.major} "
                f"(Bachelor's, undergraduate). Dates: {dates}.{gpa_text}" + (f" {notes}." if notes else ""), "resume")
            if e.coursework:
                # The resume lists "Relevant coursework" without saying at which school each course was taken.
                add("education.coursework", "Relevant coursework (school not specified on the resume): "
                    + ", ".join(e.coursework), "resume")
        if cur is not None:
            if gpa := st.get("education.current.gpa"):
                add("education.current.gpa", gpa.text, gpa.source)
            elif cur.gpa:
                add("education.current.gpa", f"Current GPA at {cur.school}: {cur.gpa}", "resume")
            if tr := st.get("education.transfer"):
                add("education.transfer", tr.text, tr.source)
            standing = self._standing(cur.grad_year)
            add("education.standing",
                f"Class standing: {standing} (expected graduation {cur.grad_month} {cur.grad_year}); not a senior"
                if standing != "senior" else f"Class standing: senior (graduating {cur.grad_month} {cur.grad_year})",
                "resume (inferred from expected graduation)")
            if cur.grad_year and cur.grad_year > self.today.year + 1:
                add("education.enrollment",
                    f"Will return to {cur.school} for at least another semester after a Summer {self.today.year + 1} "
                    f"internship; full-time student during the academic year (fall and spring) until "
                    f"{cur.grad_month} {cur.grad_year}", "resume (inferred from expected graduation)")

        for x in p.experience:
            add("experience", f"{x.title} at {x.company}" + (f", {x.location}" if x.location else "")
                + f" ({x.start} - {x.end}): " + " ".join(x.bullets), "resume")
        ends = [_ym(x.end) for x in p.experience if not re.search(r"present|current|now", x.end or "", re.I)]
        if p.experience and all(ends) and not any(re.search(r"present|current|now", x.end or "", re.I)
                                                    for x in p.experience):
            last = max(e for e in ends if e)
            add("experience.current", "Not currently employed (most recent position ended "
                f"{['', 'January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'][last[1]]} "
                f"{last[0]}); full-time student. Has never worked for any employer other than those listed here.",
                "resume (inferred)")
        for pr in p.projects:
            add("project", f"Project {pr.name}" + (f" ({', '.join(pr.tech)})" if pr.tech else "")
                + (f", {pr.dates}" if pr.dates else "") + (f", {pr.url}" if pr.url else "") + ": "
                + " ".join(pr.bullets), pr.source or "resume")
        for k, v in p.skills.items():
            add(f"skills.{k}", f"Skills ({k.replace('_', ' ')}): " + ", ".join(v), "resume")
        add("credentials.certifications", "Holds no professional certifications (none listed on the resume)",
            "resume (inferred)")

        # Work authorization: only what the person stated (never inferred). These facts are left out of the
        # default prompt block (see `block`): forms answer them locally from the profile.
        wa = p.work_authorization
        if wa.us_citizen is not None:
            add("work_auth.citizenship", "U.S. citizen" if wa.us_citizen else "Not a U.S. citizen", "profile")
        if wa.authorized_us is not None:
            add("work_auth.authorized", ("Authorized" if wa.authorized_us else "Not authorized") + " to work in the U.S.",
                "profile")
        if wa.needs_sponsorship is not None:
            add("work_auth.sponsorship_now", ("Needs" if wa.needs_sponsorship else "Does not need")
                + " visa sponsorship now", "profile")
        if wa.sponsorship_future is not None:
            add("work_auth.sponsorship_future", ("Will" if wa.sponsorship_future else "Will not")
                + " need visa sponsorship in the future", "profile")
        if wa.has_clearance is not None:
            add("work_auth.clearance", (f"Holds a security clearance{f' ({wa.clearance_level})' if wa.clearance_level else ''}"
                                        if wa.has_clearance else "Holds no security clearance (none current or past)"),
                "profile")
        if wa.willing_to_obtain_clearance is not None:
            add("work_auth.clearance_willing", ("Willing" if wa.willing_to_obtain_clearance else "Not willing")
                + " to obtain a security clearance", "profile")
        if wa.over_18 is not None:
            add("identity.age", "At least 18 years old" if wa.over_18 else "Under 18", "profile")

        prefs = p.preferences
        if prefs.target_terms:
            add("availability.terms", "Looking for internships in: " + ", ".join(prefs.target_terms), "profile")
        if prefs.start_date:
            add("availability.start", f"Earliest internship start: {prefs.start_date}", "profile")
        for topic in ("availability.summary", "availability.end"):
            if f := st.get(topic):
                add(topic, f.text, f.source)
        if wa.willing_to_relocate is not None:
            add("location.relocation", ("Willing" if wa.willing_to_relocate else "Not willing")
                + " to relocate anywhere in the U.S. for an internship", "profile")
        if wa.willing_onsite is not None:
            add("location.onsite", ("Willing" if wa.willing_onsite else "Not willing")
                + " to work fully on-site / in person at any U.S. office", "profile")
        if per.languages:
            add("languages.profile", "Spoken languages: " + ", ".join(
                f"{lang.name}" + (f" ({lang.proficiency})" if lang.proficiency else "") for lang in per.languages),
                "profile")
        if p.certifications:
            out[:] = [f for f in out if f.topic != "credentials.certifications"]
            add("credentials.certifications", "Certifications: " + ", ".join(p.certifications), "resume")
        if p.achievements:
            add("achievements", "Honors and achievements: " + "; ".join(p.achievements), "resume")
        for f in st.facts:
            if f.topic.startswith(("languages", "interests", "location.", "preferences", "other")) \
                    and f.topic not in {"location.relocation", "location.onsite"}:
                add(f.topic, f.text, f.source)
        if st.hobbies:
            add("personal.hobbies", "Personal interests and activities: " + ", ".join(st.hobbies), st.hobbies_source)
        if p.summary:
            add("summary", "Summary: " + " ".join(p.summary.split()), "profile")
        return out

    def _standing(self, grad_year: int | None) -> str:
        t = self.today
        if not grad_year:
            return "student"
        remaining = grad_year - (t.year + (1 if t.month >= 8 else 0))
        return {0: "senior", 1: "junior", 2: "sophomore", 3: "freshman"}.get(remaining, "student")

    # ------------------------------------------------------------ reading
    def get(self, fact_id: str) -> Fact | None:
        return self._by_id.get(fact_id.strip().strip("[]"))

    def find(self, prefix: str) -> list[Fact]:
        return [f for f in self.facts if f.topic == prefix or f.topic.startswith(prefix + ".")]

    SENSITIVE_TOPICS = ("work_auth.",)

    def block(self, sensitive: bool = False) -> str:
        """The facts block for prompts: one line per fact with its id and source. Work authorization is included
        only when `sensitive` (a work-authorization question the local rules could not answer)."""
        facts = [f for f in self.facts if sensitive or not f.topic.startswith(self.SENSITIVE_TOPICS)]
        return "<candidate>\n" + "\n".join(f"[{f.id}] ({f.source}) {f.text}" for f in facts) + "\n</candidate>"

    def snapshot(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps({"generated": self.today.isoformat(),
                                          "facts": [asdict(f) for f in self.facts]}, indent=2))

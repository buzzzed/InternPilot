"""What kind of opportunity a posting is, independent of any candidate (discovery stage 1).

Employers name internships many ways ("Student Researcher", "Summer Analyst", "Co-op", "Industrial Placement",
"University Student - Software"), and some titles that contain "intern" are not internships ("Internship Program
Manager"). `classify` reads the title first and the description second and returns:

* kind: internship | uncertain | new_grad | apprenticeship | full_time
  - internship  : an internship, co-op, placement or student position
  - uncertain   : could be one (e.g. "University Recruiting - Engineer" with no clear wording); kept and labelled
  - new_grad / apprenticeship / full_time : not an internship; stored for audit, never listed as one
* confidence 0..1, the season the posting states ("" when it doesn't say: never guessed), and short reasons.

`CANDIDATE` is the cheap title test the job-board readers use to decide which postings to fetch in full. It is
deliberately broad: anything it lets through is classified properly here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

LISTED_KINDS = ("internship", "uncertain")      # what Explore and the matcher treat as internships

# Broad title screen (readers fetch details only for these).
CANDIDATE = re.compile(
    r"\b(intern|interns|internship|internships|co-?op|co-?ops|coop|student|students|undergrad\w*|university|campus|"
    r"summer\s+(?:analyst|associate|engineer|analysts|associates|program|scholar|fellow|researcher|technology)|"
    r"industrial\s+placement|placement\s+(?:year|student)|year\s+in\s+industry|working\s+student|werkstudent|"
    r"practicum|stagiaire|new\s+grad|apprentic\w*|early[- ]careers?|trainee)\b", re.I)

_INTERN_WORD = re.compile(r"\b(intern|interns|internship|internships|co-?op|co-?ops|coop|summer\s+(?:analyst|associate)s?|"
                          r"industrial\s+placement|placement\s+(?:year|student)|year\s+in\s+industry|working\s+student|"
                          r"werkstudent|practicum|stagiaire)\b", re.I)
_STUDENT_ROLE = re.compile(
    r"\b(student\s+(?:engineer|developer|researcher|research|worker|trainee|assistant|technician|programmer|"
    r"position|employee|scientist|analyst|associate|software|hardware|program)|undergraduate\s+(?:research\w*|"
    r"engineer\w*|student|scholar|program)|university\s+student|engineering\s+student|college\s+student|"
    r"(?:summer|student)\s+(?:engineer|researcher|scholar|fellow|technology|program))\b", re.I)
# Staff who run internship programs or recruit students.
_STAFF = re.compile(
    r"\b(intern(?:ship)?s?|university|campus|early[- ]careers?|student|co-?op)\s+(?:program\s+)?(?:recruit\w*|"
    r"manager|coordinator|lead|specialist|partner|director|advisor|administrator|programs?\s+(?:manager|lead|"
    r"coordinator|specialist))\b|\b(recruiter|talent acquisition|program manager)\b.*\b(university|campus|"
    r"intern|early career|student)", re.I)
_NEW_GRAD = re.compile(
    r"\b(new\s+grad(?:uate)?s?|new\s+college\s+grad\w*|recent\s+grad\w*|university\s+grad\w*|college\s+grad\w*|"
    r"graduate\s+(?:engineer|program|scheme|rotation|software|hardware|analyst|associate|trainee|developer)|"
    r"early[- ]careers?\s+(?:engineer|software|hardware|program|analyst)|entry[- ]level|class\s+of\s+20\d\d|"
    r"(?:20)?\d\d\s*/\s*(?:20)?\d\d\s+grad|'\d\d\s*/\s*'\d\d)\b", re.I)
_APPRENTICE = re.compile(r"\bapprentic\w*\b", re.I)
_SENIOR = re.compile(r"\b(senior|sr\.?|staff|principal|lead|manager|director|head\s+of|vp|vice\s+president|architect)\b",
                     re.I)

# Description cues.
_D_INTERN = re.compile(r"\b(internships?|interns?|co-?op|summer\s+(?:program|cohort|internship)|\d{1,2}[- ]week\s+"
                       r"(?:program|internship|placement)|return(?:ing)?\s+to\s+(?:school|campus|your\s+studies)|"
                       r"currently\s+(?:enrolled|pursuing)|rising\s+(?:junior|senior|sophomore)s?)\b", re.I)
_D_FULLTIME = re.compile(r"\b(full[- ]time\s+(?:permanent|position|role|employment|opportunit\w+)|permanent\s+(?:role|"
                         r"position)|new\s+grad(?:uate)?s?|recent(?:ly)?\s+graduat\w+|have\s+graduated|"
                         r"[3-9]\+?\s+years\s+of\s+(?:professional\s+|industry\s+|relevant\s+)?experience)\b", re.I)

_SEASON = re.compile(r"\b(summer|fall|autumn|winter|spring)\s*(?:of\s+)?[-'’]?\s*(20\d\d)\b", re.I)
_SEASON_IN_TEXT = re.compile(_SEASON.pattern + r"\s+(?:intern|internship|internships|co-?op|program|cohort|term|"
                             r"session)\b", re.I)
_SEASON_RANGE = re.compile(r"\b(may|june)\s*(?:[-–]|to|through)\s*(?:july|august|september)\s*,?\s*(20\d\d)\b", re.I)


@dataclass
class Classification:
    kind: str
    confidence: float
    season: str = ""
    reasons: list[str] = field(default_factory=list)

    @property
    def listed(self) -> bool:
        return self.kind in LISTED_KINDS


def season_of(title: str, description: str = "") -> str:
    """The term the posting states: from the title, or from the description only when written as a term
    ("Summer 2027 internship", "May–August 2027"), never from dates like "graduating Fall 2026"."""
    m = _SEASON.search(title or "") or _SEASON_IN_TEXT.search(description or "")
    if m:
        s = m.group(1).capitalize()
        return f"{'Fall' if s == 'Autumn' else s} {m.group(2)}"
    r = _SEASON_RANGE.search(description or "")
    return f"Summer {r.group(2)}" if r else ""


def classify(title: str, description: str = "") -> Classification:
    t = re.sub(r"\s+", " ", title or "").strip()
    d = description or ""
    season = season_of(t, d)
    head = d[:6000]

    if _STAFF.search(t):
        return Classification("full_time", 0.9, season, ["runs or recruits for a student program"])
    intern_title = bool(_INTERN_WORD.search(t))
    if intern_title:
        # "Senior Software Engineer, Intern Tools" is staff; "Software Engineer Intern" is an internship.
        if _SENIOR.search(t) and re.search(r"\bintern\w*\s+(?:tools?|platform|team|experience|systems?)\b", t, re.I):
            return Classification("full_time", 0.7, season, ["staff role about internships"])
        if _APPRENTICE.search(t) and not re.search(r"\bintern", t, re.I):
            return Classification("apprenticeship", 0.8, season, ["apprenticeship"])
        return Classification("internship", 0.97, season, ["title says internship / co-op"])
    if _STUDENT_ROLE.search(t):
        if _D_FULLTIME.search(head) and not _D_INTERN.search(head):
            return Classification("uncertain", 0.5, season, ["student title, description reads full-time"])
        return Classification("internship", 0.85, season, ["student position"])
    if _APPRENTICE.search(t):
        return Classification("apprenticeship", 0.85, season, ["apprenticeship"])
    if _NEW_GRAD.search(t):
        return Classification("new_grad", 0.9, season, ["new-graduate role"])
    if re.search(r"\b(university|campus|early[- ]careers?|undergrad\w*|students?)\b", t, re.I):
        # "University Recruiting: Software Engineer", "Campus - Hardware": the description decides.
        di, df = len(_D_INTERN.findall(head)), len(_D_FULLTIME.findall(head))
        if di >= 2 and di > df:
            return Classification("internship", 0.7, season, ["university title, description describes an internship"])
        if df > di:
            return Classification("new_grad", 0.65, season, ["university title, description describes a full-time role"])
        return Classification("uncertain", 0.5, season, ["university/student program; type not stated"])
    if _SENIOR.search(t):
        return Classification("full_time", 0.9, season, ["experienced-hire title"])
    di = len(_D_INTERN.findall(head))
    if di >= 3 and not _D_FULLTIME.search(head):
        return Classification("uncertain", 0.45, season, ["title doesn't say; description mentions internships"])
    return Classification("full_time", 0.6, season, ["no internship wording"])

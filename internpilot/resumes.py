"""Resume versions and what is read from them.

Every uploaded PDF is kept (``data/resumes/<id>-<sha>.pdf``, mode 600) with a row in ``resumes``. Exactly one is
active: its bytes are copied to ``application.resume_path``, the file every application attaches, so the agent
always uploads the active version and records its SHA-256.

Reading a resume: the PDF's text goes to the model once per version (``resume_extract``) with a schema that has
no place for work authorization, citizenship or self-identification, so none of that can be inferred from a
resume. The result is a *proposal*: the person reviews it section by section and only what they accept is written
to the profile (``apply``). Without a model, contact details are still read locally.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from .schema import resumes

MAX_BYTES = 10 * 1024 * 1024


class ResumeError(ValueError):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


# ------------------------------------------------------------------ what the model may return
def _all_required(schema: dict[str, Any]) -> None:
    schema["required"] = list(schema.get("properties", {}))


class X(BaseModel):
    """Every field is required in the schema the model fills (empty when the resume doesn't say it): optional
    fields multiply the size of the output grammar past what structured output accepts. Python code may still
    omit them."""
    model_config = ConfigDict(json_schema_extra=_all_required)


class XLink(X):
    kind: str = Field(description="linkedin, github, portfolio or other")
    url: str


class XPersonal(X):
    first_name: str = ""
    middle_name: str = ""
    last_name: str = ""
    email: str = ""
    phone: str = ""
    city: str = ""
    state: str = ""
    zip: str = ""
    country: str = ""
    links: list[XLink] = Field(default_factory=list)


class XEducation(X):
    school: str
    degree: str = Field("", description="as written, e.g. 'B.S.' or 'Bachelor of Science'")
    major: str = ""
    minor: str = ""
    concentration: str = ""
    start: str = Field("", description="as written, e.g. 'Aug 2025'")
    end: str = Field("", description="graduation, expected graduation or transfer date as written, e.g. 'May 2029'")
    expected: bool = Field(False, description="true when the end date is an expected/anticipated graduation")
    gpa: str = Field("", description="only a GPA printed for THIS institution, exactly as written; else empty")
    gpa_scale: str = ""
    honors: list[str] = Field(default_factory=list)
    coursework: list[str] = Field(default_factory=list, description="only courses listed under this institution")


class XExperience(X):
    title: str
    company: str
    location: str = ""
    employment_type: str = Field("", description="internship, full-time, part-time, research, leadership, volunteer, "
                                                 "or empty when the resume does not say")
    start: str = ""
    end: str = ""
    current: bool = False
    bullets: list[str] = Field(default_factory=list, description="verbatim")


class XProject(X):
    name: str
    tech: list[str] = Field(default_factory=list)
    dates: str = ""
    url: str = ""
    bullets: list[str] = Field(default_factory=list, description="verbatim")


class XSkillGroup(X):
    category: str = Field(description="the resume's own heading, e.g. 'Languages', 'Hardware'")
    items: list[str]


class ResumeExtract(X):
    personal: XPersonal = Field(default_factory=XPersonal)
    education: list[XEducation] = Field(default_factory=list)
    experience: list[XExperience] = Field(default_factory=list)
    projects: list[XProject] = Field(default_factory=list)
    skills: list[XSkillGroup] = Field(default_factory=list)
    coursework: list[str] = Field(default_factory=list, description="relevant coursework not tied to one school")
    certifications: list[str] = Field(default_factory=list)
    achievements: list[str] = Field(default_factory=list, description="honors, awards, competitions")
    spoken_languages: list[str] = Field(default_factory=list)


PROMPT = """Read this resume and return what it states, in the schema given.

Rules:
- Copy facts exactly as written: names, titles, dates ("May 2029"), numbers, GPAs, bullets (verbatim, one per
  item). Do not summarize, improve, merge or reorder bullets.
- Never infer or guess. If the resume does not state something, leave it empty. In particular do not infer
  citizenship, work authorization, visa or sponsorship status, security clearance, age, gender, race, ethnicity,
  veteran or disability status: the schema has no place for them.
- Education: one entry per institution. A GPA belongs only to the institution it is printed next to; never copy
  one school's GPA to another. Mark expected=true when the date is an expected or anticipated graduation. A school
  the person transferred from is still its own entry.
- Coursework: put courses under the institution only when the resume lists them there; otherwise in coursework.
- Skills: keep the resume's own groupings and headings.

<resume>
{text}
</resume>"""


# ------------------------------------------------------------------ local reading (no model)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}")
_URL = re.compile(r"(?:https?://)?(?:www\.)?((?:linkedin\.com/in|github\.com)/[\w.-]+)", re.I)


def local_extract(text: str) -> ResumeExtract:
    """Contact details read without a model (the fallback, and a cross-check of the model's output)."""
    x = ResumeExtract()
    if m := _EMAIL.search(text):
        x.personal.email = m.group(0)
    if m := _PHONE.search(text):
        x.personal.phone = m.group(0).strip()
    for m in _URL.finditer(text):
        u = "https://" + m.group(1)
        kind = "linkedin" if "linkedin" in u.lower() else "github"
        if not any(link.kind == kind for link in x.personal.links):
            x.personal.links.append(XLink(kind=kind, url=u))
    return x


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _same_school(a: str, b: str) -> bool:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return False
    if na == nb or na in nb or nb in na:
        return True
    # "Georgia Tech" vs "Georgia Institute of Technology"
    alias = {"georgia tech": "georgia institute of technology", "gsu": "georgia state university"}
    return alias.get(na, na) == alias.get(nb, nb)


def _month_year(s: str) -> tuple[str, int | None]:
    m = re.search(r"([A-Za-z]+)\.?\s+(\d{4})", s or "")
    if not m:
        y = re.search(r"\b(20\d\d|19\d\d)\b", s or "")
        return "", int(y.group(1)) if y else None
    months = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
              "november", "december"]
    full = next((x for x in months if x.startswith(m.group(1).lower()[:3])), "")
    return full.capitalize(), int(m.group(2))


# ------------------------------------------------------------------ versions
class ResumeStore:
    def __init__(self, db, active_path: str | Path, data_dir: str | Path):  # noqa: ANN001
        self.db = db
        self.active_path = Path(active_path)
        self.dir = Path(data_dir) / "resumes"

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def rows(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db._all(select(resumes).order_by(resumes.c.id.desc()))]

    def get(self, rid: int) -> dict[str, Any] | None:
        rows = self.db._all(select(resumes).where(resumes.c.id == rid))
        return dict(rows[0]) if rows else None

    def active(self) -> dict[str, Any] | None:
        rows = self.db._all(select(resumes).where(resumes.c.active == 1))
        return dict(rows[0]) if rows else None

    def file(self, row: dict[str, Any]) -> Path:
        return self.dir / row["stored"]

    def bootstrap(self) -> None:
        """The resume that was already in place before versions existed becomes version 1."""
        if self.rows() or not self.active_path.exists():
            return
        self._store(self.active_path.read_bytes(), self.active_path.name, activate=False)
        row = self.rows()[0]
        self.db._exec(update(resumes).where(resumes.c.id == row["id"]).values(active=1))

    def _store(self, data: bytes, filename: str, activate: bool = True) -> dict[str, Any]:
        sha = hashlib.sha256(data).hexdigest()
        existing = [r for r in self.rows() if r["sha256"] == sha and self.file(r).exists()]
        if existing:
            row = existing[0]
        else:
            self.dir.mkdir(parents=True, exist_ok=True)
            os.chmod(self.dir, 0o700)
            with self.db._tx() as conn:
                rid = conn.execute(resumes.insert().values(
                    sha256=sha, filename=(Path(filename).name or "resume.pdf")[:120], bytes=len(data),
                    uploaded_at=self._now(), active=0)).inserted_primary_key[0]
            stored = f"{rid}-{sha[:12]}.pdf"
            _atomic(self.dir / stored, data)
            self.db._exec(update(resumes).where(resumes.c.id == rid).values(stored=stored))
            row = self.get(rid) or {}
        if activate:
            self.activate(row["id"])
            row = self.get(row["id"]) or row
        return row

    def upload(self, data: bytes, filename: str) -> dict[str, Any]:
        if not data.startswith(b"%PDF-"):
            raise ResumeError(422, "the resume must be a PDF")
        if len(data) > MAX_BYTES:
            raise ResumeError(413, "the resume must be under 10 MB")
        return self._store(data, filename)

    def activate(self, rid: int) -> dict[str, Any]:
        row = self.get(rid)
        if row is None or not self.file(row).exists():
            raise ResumeError(404, "no such resume")
        self.active_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic(self.active_path, self.file(row).read_bytes())
        with self.db._tx() as conn:
            conn.execute(update(resumes).values(active=0))
            conn.execute(update(resumes).where(resumes.c.id == rid).values(active=1))
        return self.get(rid) or row

    def delete(self, rid: int) -> None:
        row = self.get(rid)
        if row is None:
            raise ResumeError(404, "no such resume")
        if row["active"]:
            raise ResumeError(409, "that is the resume applications use; make another one active first")
        self.file(row).unlink(missing_ok=True)
        self.db._exec(resumes.delete().where(resumes.c.id == rid))

    def wipe(self) -> int:
        n = len(self.rows())
        shutil.rmtree(self.dir, ignore_errors=True)
        self.db._exec(resumes.delete())
        self.active_path.unlink(missing_ok=True)
        return n

    # ------------------------------------------------------------ reading
    def text(self, row: dict[str, Any]) -> str:
        from .resume_check import resume_text

        return resume_text(self.file(row))

    def extract(self, rid: int, llm=None, force: bool = False) -> dict[str, Any]:  # noqa: ANN001
        """Read the resume once per version (cached on the row). Returns {'extract', 'model', 'error'}."""
        row = self.get(rid)
        if row is None:
            raise ResumeError(404, "no such resume")
        if row.get("extracted") and not force:
            return {"extract": json.loads(row["extracted"]), "model": row.get("extract_model"),
                    "error": row.get("extract_error")}
        text = self.text(row)
        if not text.strip():
            raise ResumeError(422, "this PDF has no readable text (a scanned image?); upload a text PDF")
        local = local_extract(text)
        x, model, error = local, "local", None
        if llm is not None:
            from .llm import LLMUnavailable

            try:
                x = _read_with_model(llm, PROMPT.format(text=text[:30000]))
                model = getattr(llm, "model_for", lambda p: "model")("resume_extract")
                # Contact details are checked against the local reading: a model must not "correct" an email.
                if local.personal.email and x.personal.email.lower() != local.personal.email.lower():
                    x.personal.email = local.personal.email
            except LLMUnavailable as e:
                error = f"AI reading unavailable ({e}); only contact details were read"
        else:
            error = "AI reading is off; only contact details were read"
        data = x.model_dump(mode="json")
        self.db._exec(update(resumes).where(resumes.c.id == rid).values(
            extracted=json.dumps(data), extracted_at=self._now(), extract_model=model, extract_error=error))
        return {"extract": data, "model": model, "error": error}


def _read_with_model(llm, prompt: str) -> ResumeExtract:  # noqa: ANN001
    """Structured output when the API accepts the schema; a long resume schema can exceed its grammar limit, and
    then the model writes the same JSON as text, which is validated against the same schema (and rejected, not
    patched up, when it doesn't fit)."""
    from pydantic import ValidationError

    from .llm import LLMUnavailable

    try:
        return llm.structured("resume_extract", prompt, ResumeExtract, max_tokens=12000)
    except LLMUnavailable as e:
        if "grammar" not in str(e).lower():
            raise
    schema = json.dumps(ResumeExtract.model_json_schema())
    raw = llm.text("resume_extract", f"{prompt}\n\nReply with only one JSON object that matches this JSON Schema, "
                                     f"with no other text:\n{schema}", max_tokens=12000)
    start, end = raw.find("{"), raw.rfind("}")
    try:
        return ResumeExtract.model_validate_json(raw[start:end + 1] if start >= 0 else raw)
    except ValidationError as e:
        raise LLMUnavailable(f"the reading didn't match the expected format ({e.error_count()} problems)") from e


def _atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ------------------------------------------------------------------ proposals: extracted vs profile
SECTIONS = ("personal", "education", "experience", "projects", "skills", "certifications", "achievements")


def proposals(x: dict[str, Any], profile: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """For each section, what the profile would look like after accepting the resume's version, and whether
    that differs from now. Nothing is written here."""
    out = {}
    for sec in SECTIONS:
        cur = profile.get(sec)
        if sec != "personal" and not x.get(sec):
            # Nothing read for this section (a failed or partial reading, or a resume without one): never offer
            # to replace what the profile has with nothing.
            out[sec] = {"current": cur, "proposed": cur, "changed": False}
            continue
        new = _reconcile(sec, cur, merge_section(sec, x, profile))
        out[sec] = {"current": cur, "proposed": new, "changed": _canon(cur) != _canon(new)}
    return out


# The same fact written another way is not a change: the profile keeps its own spelling, so "Review what's on
# it" only shows what the resume really says differently, and accepting it never makes a field worse.
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DEGREES = {"bachelorofscience": "bs", "bsc": "bs", "bachelorofarts": "ba", "masterofscience": "ms", "msc": "ms",
            "masterofengineering": "meng", "bachelorofengineering": "be", "doctorofphilosophy": "phd"}
_ITEM_KEY = {"education": "school", "experience": "title", "projects": "name"}


def _empty(v: Any) -> bool:
    return v is None or v == "" or v == [] or v == {}


def _date_key(s: str) -> tuple[str, str]:
    low = s.lower()
    month = next((m for m in _MONTHS if re.search(rf"\b{m}", low)), "")
    year = (re.findall(r"\b(?:19|20)\d{2}\b", low) or [""])[-1]
    return month, year


def _equiv(key: str, a: str, b: str) -> bool:
    """True when b says what a says (a is the profile's value, b the resume's)."""
    na, nb = " ".join(a.split()).casefold(), " ".join(b.split()).casefold()
    if na == nb:
        return True
    url = re.compile(r"^(https?://)?(www\.)?|/+$")
    if "/" in na and url.sub("", na) == url.sub("", nb):
        return True
    if key == "degree":
        d = lambda s: _DEGREES.get(re.sub(r"[^a-z]", "", s), re.sub(r"[^a-z]", "", s))  # noqa: E731
        return d(na) == d(nb)
    if key in ("start", "end", "dates") or re.search(r"\b(19|20)\d{2}\b", na):
        (ma, ya), (mb, yb) = _date_key(na), _date_key(nb)
        if ma and ma == mb and (ya == yb or not yb) and len(re.findall(r"\d{4}", na)) <= 1:
            return True  # "Aug 2025" = "August 2025"; "May" read without its year is not better than "May 2023"
        ra, rb = re.sub(r"[^a-z0-9]", "", na), re.sub(r"[^a-z0-9]", "", nb)
        if ra and ra == re.sub(r"(" + "|".join(_MONTHS) + r")[a-z]*", r"\1", rb):
            return True
        short = lambda s: re.sub(r"\b(" + "|".join(_MONTHS) + r")[a-z]*", r"\1", s)  # noqa: E731
        return re.sub(r"[^a-z0-9]", "", short(na)) == re.sub(r"[^a-z0-9]", "", short(nb))
    return False


def _keep_same(cur: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    out = dict(new)
    for k, cv in cur.items():
        nv = out.get(k)
        if k not in out:
            out[k] = cv
            continue
        if _empty(cv):
            continue
        if _empty(nv):
            out[k] = cv  # the resume doesn't say: keep what the profile knows (a project link, a source)
        elif isinstance(cv, str) and isinstance(nv, str) and _equiv(k, cv, nv):
            out[k] = cv
        elif isinstance(cv, dict) and isinstance(nv, dict):
            out[k] = _keep_same(cv, nv)
        elif isinstance(cv, list) and isinstance(nv, list) and all(isinstance(i, str) for i in cv + nv) \
                and {i.casefold() for i in nv} <= {i.casefold() for i in cv}:
            out[k] = cv  # the resume lists fewer: the profile's fuller list stays
    if isinstance(out.get("state"), str) and out["state"].upper() == str(cur.get("state_abbr", "")).upper() \
            and cur.get("state"):
        out["state"] = cur["state"]  # "GA" where the profile says "Georgia"
    return out


def _reconcile(sec: str, cur: Any, new: Any) -> Any:
    if _empty(cur):
        return new
    if sec == "personal":
        return _keep_same(cur, new)
    if sec in _ITEM_KEY:
        key = _ITEM_KEY[sec]
        out = []
        for n in new:
            if sec == "education":
                c = next((e for e in cur if _same_school(e.get("school", ""), n.get("school", ""))), None)
            else:
                c = next((e for e in cur if _norm(e.get(key, "")) == _norm(n.get(key, ""))), None)
            out.append(_keep_same(c, n) if c else n)
        return out
    return new  # skills, certifications, achievements: claims, so the latest resume's list is the list


def _canon(v: Any) -> str:
    """Comparable form: a field that is missing, empty or false is the same as not set."""
    def prune(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: prune(v) for k, v in x.items() if not _empty(prune(v)) and v is not False}
        if isinstance(x, list):
            return [prune(i) for i in x]
        return x
    return json.dumps(prune(v), sort_keys=True, default=str)


def merge_section(sec: str, x: dict[str, Any], profile: dict[str, Any]) -> Any:  # noqa: C901
    """The section as it would be with the resume's facts, keeping everything the resume cannot know (GPA status
    at a new school, enrollment status, which school is current, projects sourced from GitHub, preferences)."""
    if sec == "personal":
        cur = dict(profile.get("personal") or {})
        p = x.get("personal") or {}
        for k in ("first_name", "middle_name", "last_name", "email", "phone"):
            if p.get(k):
                v = p[k]
                cur[k] = v.title() if k.endswith("_name") and v.isupper() else v
        addr = dict(cur.get("address") or {})
        for k in ("city", "state", "zip", "country"):
            if p.get(k):
                addr[k] = p[k]
        cur["address"] = addr
        links = dict(cur.get("links") or {})
        for link in p.get("links") or []:
            kind = link.get("kind") or "other"
            if link.get("url"):
                links[kind] = link["url"]
        cur["links"] = links
        langs = list(cur.get("languages") or [])
        for lang in x.get("spoken_languages") or []:
            if not any(_norm(item.get("name", "")) == _norm(lang) for item in langs):
                langs.append({"name": lang, "proficiency": ""})
        cur["languages"] = langs
        return cur
    if sec == "education":
        old = [dict(e) for e in profile.get("education") or []]
        out = []
        for xe in x.get("education") or []:
            prev = next((e for e in old if _same_school(e.get("school", ""), xe["school"])), None)
            e = dict(prev or {})
            e["school"] = prev["school"] if prev else xe["school"]
            for k in ("degree", "major", "minor", "concentration", "start", "end"):
                if xe.get(k):
                    e[k] = xe[k]
            # A GPA only from this school's own line; a school with "not established" keeps that status.
            if xe.get("gpa"):
                e["gpa"] = xe["gpa"]
                if xe.get("gpa_scale"):
                    e["gpa_scale"] = xe["gpa_scale"]
                if e.get("gpa_status") == "not_established":
                    e["gpa_status"] = ""
            if xe.get("honors"):
                e["honors"] = xe["honors"]
            if xe.get("coursework"):
                e["coursework"] = xe["coursework"]
            if xe.get("expected") and xe.get("end"):
                month, year = _month_year(xe["end"])
                e["grad_month"], e["grad_year"] = month or e.get("grad_month", ""), year or e.get("grad_year")
                if prev is None:
                    e["current"], e["status"] = True, e.get("status") or "enrolled"
            out.append(e)
        # Schools the resume no longer lists are kept: a transfer school may simply have been dropped from it.
        for e in old:
            if not any(_same_school(e.get("school", ""), o["school"]) for o in out):
                out.append(e)
        if x.get("coursework") and out and not any(xe.get("coursework") for xe in x.get("education") or []):
            cur = next((e for e in out if e.get("current")), out[0])
            cur["coursework"] = x["coursework"]
        return out
    if sec == "experience":
        old = [dict(e) for e in profile.get("experience") or []]
        out = []
        for xe in x.get("experience") or []:
            prev = next((e for e in old if _norm(e.get("company", "")) == _norm(xe["company"])
                         and _norm(e.get("title", "")) == _norm(xe["title"])), None)
            e = dict(prev or {})
            e.update({k: xe[k] for k in ("title", "company", "location", "start", "end", "bullets") if xe.get(k)})
            (sm, sy), (_, ey) = _date_key(xe.get("start", "")), _date_key(xe.get("end", ""))
            if sm and not sy and ey and not prev:
                e["start"] = f"{xe['start'].strip()} {ey}"
            e["current"] = bool(xe.get("current"))
            if xe.get("employment_type"):
                e["employment_type"] = xe["employment_type"]
            out.append(e)
        return out
    if sec == "projects":
        kept = [dict(p) for p in profile.get("projects") or [] if p.get("source")]  # e.g. from a GitHub repository
        out = [{k: v for k, v in xp.items() if v not in ("", [], None)} for xp in x.get("projects") or []]
        return out + [p for p in kept if not any(_norm(p["name"]) == _norm(o["name"]) for o in out)]
    if sec == "skills":
        groups = x.get("skills") or []
        if not groups:
            return profile.get("skills") or {}
        skills: dict[str, list[str]] = {}
        for g in groups:
            key = re.sub(r"[^a-z0-9]+", "_", g["category"].lower()).strip("_") or "skills"
            skills.setdefault(key, []).extend(i for i in g["items"] if i)
        return skills
    if sec in {"certifications", "achievements"}:
        return list(x.get(sec) or []) or list(profile.get(sec) or [])
    raise KeyError(sec)

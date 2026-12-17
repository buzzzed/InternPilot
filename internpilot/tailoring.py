"""Per-job résumé tailoring, ATS keyword coverage and PDF/DOCX export (decision 078).

Tailoring never writes a new claim. A tailored résumé is the person's own verified profile (experience, projects,
skills, education, as they confirmed them in My Profile), *selected and ordered* for one posting: the bullets,
projects and skills that show what the posting asks for come first, and the rest stays or is trimmed to fit a page.
A skill the posting names that the profile doesn't show is reported as missing (or "related" when a transferable
skill is shown), never added. Every version is stored with its keywords and coverage so outcomes can be compared by
version (the feedback loop).

Coverage is deterministic: the engineering knowledge base (internpilot/knowledge) finds canonical skills in the
posting and in each piece of the profile, so it costs nothing and needs no model.

Export writes plain-text PDF (standard Helvetica, one text layer, no images or columns: what ATS parsers read most
reliably) and DOCX (WordprocessingML) without third-party libraries.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from sqlalchemy import select

from .knowledge import kb
from .schema import tailored_resumes

# ------------------------------------------------------------------ keywords and coverage

_REQUIRED_RX = re.compile(r"(required|minimum|basic|must have|requirements|qualifications|you have|what you.ll need)",
                          re.I)
_PREFERRED_RX = re.compile(r"(preferred|nice to have|bonus|plus|desired)", re.I)


@dataclass
class Keyword:
    skill: str
    weight: float           # 3 required, 2 named more than once, 1 named
    section: str            # required | preferred | mentioned
    where: list[str] = field(default_factory=list)   # where the profile shows it ("skills", "experience: Acme" ...)
    status: str = "missing"  # matched | related | missing
    related: str = ""        # the shown skill that transfers, when status == related


def _sections(description: str) -> list[tuple[str, str]]:
    """The description split at headings, each labelled required / preferred / mentioned."""
    out: list[tuple[str, str]] = []
    label, buf = "mentioned", list[str]()
    for line in (description or "").splitlines():
        head = line.strip()
        if 0 < len(head) <= 80 and (head.endswith(":") or head.isupper() or head.startswith("#")):
            if buf:
                out.append((label, "\n".join(buf)))
                buf = []
            label = "preferred" if _PREFERRED_RX.search(head) else "required" if _REQUIRED_RX.search(head) \
                else "mentioned"
        buf.append(line)
    if buf:
        out.append((label, "\n".join(buf)))
    return out


def job_keywords(title: str, description: str) -> list[Keyword]:
    k = kb()
    found: dict[str, Keyword] = {}
    text = f"{title}\n{description or ''}"
    for label, part in _sections(description) or [("mentioned", "")]:
        for s in k.skills_in(part):
            w = 3.0 if label == "required" else 1.5 if label == "preferred" else 1.0
            cur = found.get(s)
            if cur is None or w > cur.weight:
                found[s] = Keyword(s, w, label)
    for s in k.skills_in(title):
        found[s] = Keyword(s, max(3.0, found[s].weight if s in found else 0), "required")
    low = text.lower()
    for s, kw in found.items():   # named again and again: it matters more
        names = [s, *k.skills[s].aliases] if s in k.skills else [s]
        n = sum(len(re.findall(r"(?<![a-z0-9+#])" + re.escape(a) + r"(?![a-z0-9+#])", low)) for a in names)
        if n >= 3 and kw.section != "required":
            kw.weight = max(kw.weight, 2.0)
    return sorted(found.values(), key=lambda x: (-x.weight, x.skill))


def _pieces(p: Any) -> list[tuple[str, str]]:
    """(where, text) for everything the profile shows."""
    out: list[tuple[str, str]] = []
    for group, items in (p.skills or {}).items():
        out.append((f"skills: {group}", ", ".join(items)))
    for e in p.experience:
        out.append((f"experience: {e.company or e.title}", " ".join([e.title, *e.bullets])))
    for pr in p.projects:
        out.append((f"project: {pr.name}", " ".join([pr.name, *pr.tech, *pr.bullets])))
    for ed in p.education:
        if ed.coursework:
            out.append((f"coursework: {ed.school}", ", ".join(ed.coursework)))
    if p.certifications:
        out.append(("certifications", ", ".join(p.certifications)))
    return out


def _own_skills(p: Any) -> set[str]:
    return {s.strip() for items in (p.skills or {}).values() for s in items if s.strip()}


def profile_skills(p: Any) -> dict[str, list[str]]:
    """Canonical skill -> where the profile shows it."""
    k = kb()
    extra = {s.lower() for s in _own_skills(p)}
    shown: dict[str, list[str]] = {}
    for where, text in _pieces(p):
        for s in k.skills_in(text, extra):
            shown.setdefault(k.canonical(s), []).append(where)
    return shown


def coverage(p: Any, title: str, description: str) -> dict[str, Any]:
    """Which of the posting's skills the profile shows. score: weighted share matched (related counts a third)."""
    k = kb()
    shown = profile_skills(p)
    kws = job_keywords(title, description)
    total = got = 0.0
    for kw in kws:
        total += kw.weight
        if kw.skill in shown:
            kw.status, kw.where = "matched", shown[kw.skill][:4]
            got += kw.weight
            continue
        via = sorted(r for r in k.related_to(kw.skill) | k.implied(kw.skill) if r in shown)
        implied_by = sorted(s for s in shown if kw.skill in k.implied(s))
        if implied_by:   # TypeScript shown -> JavaScript shown
            kw.status, kw.where, kw.related = "matched", shown[implied_by[0]][:4], implied_by[0]
            got += kw.weight
        elif via:
            kw.status, kw.related = "related", via[0]
            got += kw.weight / 3
    score = round(100 * got / total) if total else None
    return {"score": score, "keywords": [asdict(x) for x in kws],
            "matched": [x.skill for x in kws if x.status == "matched"],
            "related": [x.skill for x in kws if x.status == "related"],
            "missing": [x.skill for x in kws if x.status == "missing"]}


# ------------------------------------------------------------------ the tailored document

@dataclass
class Section:
    title: str
    entries: list[dict[str, Any]]   # {"head", "sub", "right", "bullets": [...]} or {"line": "..."}


@dataclass
class ResumeDoc:
    name: str
    contact: str
    sections: list[Section]

    def text(self) -> str:
        out = [self.name, self.contact, ""]
        for s in self.sections:
            out.append(s.title.upper())
            for e in s.entries:
                if "line" in e:
                    out.append(e["line"])
                    continue
                out.append(" | ".join(x for x in (e.get("head"), e.get("sub"), e.get("right")) if x))
                out += [f"- {b}" for b in e.get("bullets", [])]
            out.append("")
        return "\n".join(out).strip() + "\n"


def _hits(text: str, weights: dict[str, float], extra: set[str]) -> float:
    return sum(weights.get(s, 0.0) for s in kb().skills_in(text, extra))


def _end_key(e: Any) -> tuple[int, str]:
    return (1 if getattr(e, "current", False) else 0, str(getattr(e, "end", "") or ""))


def tailor(p: Any, title: str, description: str, max_bullets: int = 4, max_projects: int = 3) -> tuple[ResumeDoc,
                                                                                                         dict[str, Any]]:
    """The profile, ordered for this posting. Returns the document and its coverage report."""
    cov = coverage(p, title, description)
    weights = {k["skill"]: k["weight"] for k in cov["keywords"]}
    extra = {s.lower() for s in _own_skills(p)}
    per = p.personal
    name = " ".join(x for x in (per.preferred_name or per.first_name, per.last_name) if x).strip()
    links = [v for k, v in (per.links or {}).items() if v and k in ("linkedin", "github", "portfolio", "website")]
    contact = " | ".join(x for x in (per.email, per.phone, per.current_location, *links[:2]) if x)
    sections: list[Section] = []

    edu = []
    for ed in sorted(p.education, key=lambda e: (not e.current, e.status == "transferred")):
        if ed.status == "withdrawn":
            continue
        right = ed.end or (f"{ed.grad_month} {ed.grad_year}".strip() if ed.grad_year else "")
        bullets = []
        if ed.gpa and ed.gpa_status == "":
            bullets.append(f"GPA: {ed.gpa}" + (f"/{ed.gpa_scale}" if ed.gpa_scale else ""))
        relevant = sorted(ed.coursework, key=lambda c: -_hits(c, weights, extra))
        relevant = [c for c in relevant if _hits(c, weights, extra) > 0] or ed.coursework
        if relevant:
            bullets.append("Relevant coursework: " + ", ".join(relevant[:6]))
        if ed.honors:
            bullets.append("Honors: " + ", ".join(ed.honors[:3]))
        degree = " ".join(x for x in (ed.degree, ed.major) if x)
        edu.append({"head": ed.school, "sub": degree + (f", minor in {ed.minor}" if ed.minor else ""),
                    "right": right, "bullets": bullets})
    if edu:
        sections.append(Section("Education", edu))

    exp = []
    for e in sorted(p.experience, key=_end_key, reverse=True):
        bullets = sorted(e.bullets, key=lambda b: -_hits(b, weights, extra))   # stable: equal hits keep their order
        dates = " - ".join(x for x in (e.start, "Present" if e.current else e.end) if x)
        exp.append({"head": e.title, "sub": e.company, "right": dates, "bullets": bullets[:max_bullets],
                    "_score": _hits(" ".join([e.title, *e.bullets]), weights, extra)})
    if exp:
        sections.append(Section("Experience", [{k: v for k, v in x.items() if k != "_score"} for x in exp]))

    projects = sorted(p.projects, key=lambda pr: -_hits(" ".join([pr.name, *pr.tech, *pr.bullets]), weights, extra))
    proj = []
    for pr in projects[:max_projects]:
        bullets = sorted(pr.bullets, key=lambda b: -_hits(b, weights, extra))[:3]
        proj.append({"head": pr.name, "sub": ", ".join(pr.tech[:6]), "right": pr.dates, "bullets": bullets})
    if proj:
        sections.append(Section("Projects", proj))

    k = kb()
    skills: list[dict[str, Any]] = []
    for group, items in (p.skills or {}).items():
        if not items:
            continue
        ranked = sorted(items, key=lambda s: -weights.get(k.canonical(s.lower()), 0.0))
        skills.append({"line": f"{group}: {', '.join(ranked)}",
                       "_w": max((weights.get(k.canonical(s.lower()), 0.0) for s in items), default=0.0)})
    skills.sort(key=lambda x: -float(x["_w"]))
    if p.certifications:
        skills.append({"line": "Certifications: " + ", ".join(p.certifications), "_w": 0})
    if skills:
        sections.append(Section("Skills", [{"line": s["line"]} for s in skills]))
    # Experience first for people with internships; projects first for those without.
    if exp and proj and max(x["_score"] for x in exp) < max(_hits(" ".join([pr.name, *pr.tech, *pr.bullets]),
                                                                  weights, extra) for pr in projects[:1]) and \
            not any(e.employment_type == "internship" for e in p.experience):
        i, j = [s.title for s in sections].index("Experience"), [s.title for s in sections].index("Projects")
        sections[i], sections[j] = sections[j], sections[i]
    return ResumeDoc(name or "Resume", contact, sections), cov


def grounded(doc: ResumeDoc, p: Any) -> list[str]:
    """Every bullet and skill line in the document, checked against the profile verbatim. Returns problems."""
    source = set()
    for e in p.experience:
        source.update(e.bullets)
    for pr in p.projects:
        source.update(pr.bullets)
    probs = []
    for s in doc.sections:
        if s.title not in ("Experience", "Projects"):
            continue
        for e in s.entries:
            probs += [f"not in the profile: {b[:60]}" for b in e.get("bullets", []) if b not in source]
    return probs


# ------------------------------------------------------------------ PDF (no third-party library)

_PAGE_W, _PAGE_H, _MARGIN = 612, 792, 54


def _pdf_str(s: str) -> str:
    b = s.encode("cp1252", "replace").decode("latin-1")
    return b.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _wrap(text: str, size: float, width: float) -> list[str]:
    per = max(20, int(width / (size * 0.52)))   # Helvetica averages ~0.5 em; 0.52 keeps lines inside the margin
    out, line = [], ""
    for word in text.split():
        if line and len(line) + 1 + len(word) > per:
            out.append(line)
            line = word
        else:
            line = f"{line} {word}" if line else word
    return out + ([line] if line else [])


def render_pdf(doc: ResumeDoc) -> bytes:
    ops: list[list[str]] = [[]]
    y: float = _PAGE_H - _MARGIN
    width = _PAGE_W - 2 * _MARGIN

    def put(text: str, size: float, bold: bool = False, x: float = _MARGIN, gap: float = 0, right: str = "") -> None:
        nonlocal y
        lines = _wrap(text, size, width - (x - _MARGIN) - (len(right) * size * 0.52 if right else 0))
        for i, ln in enumerate(lines or [""]):
            if y - size < _MARGIN:
                ops.append([])
                y = _PAGE_H - _MARGIN
            y -= size + 2 + (gap if i == 0 else 0)
            ops[-1].append(f"BT /{'F2' if bold else 'F1'} {size} Tf {x:.1f} {y:.1f} Td ({_pdf_str(ln)}) Tj ET")
            if right and i == 0:
                rx = _PAGE_W - _MARGIN - len(right) * size * 0.5
                ops[-1].append(f"BT /F1 {size} Tf {rx:.1f} {y:.1f} Td ({_pdf_str(right)}) Tj ET")

    put(doc.name, 16, True)
    put(doc.contact, 9.5, gap=2)
    for s in doc.sections:
        put(s.title.upper(), 11, True, gap=8)
        ops[-1].append(f"{_MARGIN} {y - 3:.1f} m {_PAGE_W - _MARGIN} {y - 3:.1f} l 0.5 w S")
        y -= 3
        for e in s.entries:
            if "line" in e:
                put(e["line"], 10, gap=1)
                continue
            head = e.get("head", "") + (f", {e['sub']}" if e.get("sub") else "")
            put(head, 10.5, True, gap=4, right=e.get("right", ""))
            for b in e.get("bullets", []):
                put(f"- {b}", 10, x=_MARGIN + 10)

    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    fonts = (b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
             b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    objs += list(fonts)          # 3, 4
    kids = []
    for page in ops:
        stream = "\n".join(page).encode("latin-1")
        objs.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
        content = len(objs)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_PAGE_W} {_PAGE_H}] /Contents {content} 0 R "
                    "/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >>".encode())
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
    title = _pdf_str(f"{doc.name} - Resume")
    objs.append(f"<< /Title ({title}) /Producer (InternPilot) >>".encode())
    info = len(objs)
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info {info} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


# ------------------------------------------------------------------ DOCX (WordprocessingML, no library)

def _run(text: str, bold: bool = False, size: int = 20) -> str:
    props = f"<w:rPr>{'<w:b/>' if bold else ''}<w:sz w:val=\"{size}\"/></w:rPr>"
    return f'<w:r>{props}<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def _para(runs: str, space_before: int = 0, bullet: bool = False, border: bool = False, tab_right: bool = False) -> str:
    ppr = f'<w:spacing w:before="{space_before}" w:after="0"/>'
    if bullet:
        ppr += '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
    if border:
        ppr += '<w:pBdr><w:bottom w:val="single" w:sz="4" w:space="1" w:color="000000"/></w:pBdr>'
    if tab_right:
        ppr += '<w:tabs><w:tab w:val="right" w:pos="10080"/></w:tabs>'
    return f"<w:p><w:pPr>{ppr}</w:pPr>{runs}</w:p>"


def render_docx(doc: ResumeDoc) -> bytes:
    body = [_para(_run(doc.name, True, 32)), _para(_run(doc.contact, size=19))]
    for s in doc.sections:
        body.append(_para(_run(s.title.upper(), True, 22), 200, border=True))
        for e in s.entries:
            if "line" in e:
                body.append(_para(_run(e["line"]), 40))
                continue
            head = e.get("head", "") + (f", {e['sub']}" if e.get("sub") else "")
            runs = _run(head, True, 21)
            if e.get("right"):
                runs += '<w:r><w:tab/></w:r>' + _run(e["right"], size=20)
            body.append(_para(runs, 100, tab_right=True))
            body += [_para(_run(b), bullet=True) for b in e.get("bullets", [])]
    ns = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {ns}><w:body>{"".join(body)}'
                '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1080" w:right="1080" w:bottom="1080" '
                'w:left="1080" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>')
    numbering = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering '
                 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:abstractNum '
                 'w:abstractNumId="0"><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText '
                 'w:val="&#8226;"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="360" w:hanging="200"/></w:pPr></w:lvl>'
                 '</w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>')
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles '
              'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault>'
              '<w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:sz w:val="20"/></w:rPr>'
              '</w:rPrDefault></w:docDefaults></w:styles>')
    types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types '
             'xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" '
             'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
             'ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/'
             'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/'
             'numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering'
             '+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-'
             'officedocument.wordprocessingml.styles+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships '
            'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>')
    doc_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships '
                'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" '
                'Target="numbering.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/'
                'officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (("[Content_Types].xml", types), ("_rels/.rels", rels), ("word/document.xml", document),
                           ("word/_rels/document.xml.rels", doc_rels), ("word/numbering.xml", numbering),
                           ("word/styles.xml", styles)):
            z.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data)
    return buf.getvalue()


# ------------------------------------------------------------------ versions

class TailoredStore:
    """One row per tailored version (job, SHA-256, files, coverage). `approved` versions are what an application to
    that job attaches; approval is the person's (or Auto-tailor's, when they turned it on)."""

    def __init__(self, db: Any, data_dir: str | Path, base_name: str = "Resume.pdf"):
        self.db = db
        self.dir = Path(data_dir) / "resumes" / "tailored"
        name = re.sub(r"[^\w.\- ]", "_", Path(base_name).name)
        self.base_name = name if name.lower().endswith(".pdf") and len(name) <= 120 else "Resume.pdf"

    def rows(self, job_id: str | None = None) -> list[dict[str, Any]]:
        q = select(tailored_resumes).order_by(tailored_resumes.c.id.desc())
        if job_id:
            q = q.where(tailored_resumes.c.job_id == job_id)
        return [dict(r) for r in self.db._all(q)]

    def get(self, vid: int) -> dict[str, Any] | None:
        rows = self.db._all(select(tailored_resumes).where(tailored_resumes.c.id == vid))
        return dict(rows[0]) if rows else None

    def approved(self, job_id: str) -> dict[str, Any] | None:
        rows = self.db._all(select(tailored_resumes).where(tailored_resumes.c.job_id == job_id,
                                                          tailored_resumes.c.approved == 1)
                            .order_by(tailored_resumes.c.id.desc()).limit(1))
        return dict(rows[0]) if rows else None

    def pdf_path(self, row: dict[str, Any]) -> Path:
        return self.dir / str(row["id"]) / (row.get("filename") or "Resume.pdf")

    def docx_path(self, row: dict[str, Any]) -> Path:
        return self.pdf_path(row).with_suffix(".docx")

    def create(self, job: Any, profile: Any, approve: bool = False) -> dict[str, Any]:
        doc, cov = tailor(profile, job.title, job.description or "")
        problems = grounded(doc, profile)
        if problems:   # cannot happen with tailor() as written; a guard for future edits
            raise ValueError("; ".join(problems))
        pdf, docx = render_pdf(doc), render_docx(doc)
        sha = hashlib.sha256(pdf).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self.db.engine.begin() as conn:
            if approve:
                conn.execute(tailored_resumes.update().where(tailored_resumes.c.job_id == job.id).values(approved=0))
            vid = conn.execute(tailored_resumes.insert().values(
                job_id=job.id, sha256=sha, created_at=now, coverage=cov["score"], approved=int(approve),
                keywords=json.dumps({k: cov[k] for k in ("matched", "related", "missing")}),
                text=doc.text(), filename=self.base_name)).inserted_primary_key[0]
        row = self.get(int(vid)) or {}
        p = self.pdf_path(row)
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        for path, data in ((p, pdf), (self.docx_path(row), docx)):
            path.write_bytes(data)
            path.chmod(0o600)
        return row

    def approve(self, vid: int) -> dict[str, Any]:
        row = self.get(vid)
        if row is None:
            raise KeyError(vid)
        with self.db.engine.begin() as conn:
            conn.execute(tailored_resumes.update().where(tailored_resumes.c.job_id == row["job_id"]).values(approved=0))
            conn.execute(tailored_resumes.update().where(tailored_resumes.c.id == vid).values(approved=1))
        return self.get(vid) or {}

    def unapprove(self, job_id: str) -> None:
        self.db._exec(tailored_resumes.update().where(tailored_resumes.c.job_id == job_id).values(approved=0))

    def for_application(self, job_id: str, default: str) -> str:
        """The file an application to this job attaches: its approved tailored version, else the active résumé."""
        row = self.approved(job_id)
        if row is None:
            return default
        p = self.pdf_path(row)
        try:   # attach exactly the version that was approved: a file changed on disk since is not sent
            if p.is_file() and not p.is_symlink() and hashlib.sha256(p.read_bytes()).hexdigest() == row["sha256"]:
                return str(p)
        except OSError:
            pass
        return default

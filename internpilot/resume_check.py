"""Does data/profile.yaml still say what the resume PDF says?

The agent answers from the structured profile, but uploads the PDF. When someone replaces the resume (Settings ->
Profile & resume) the two can drift apart: a new project on the PDF the profile doesn't know, or an old number in
the profile the PDF no longer has. This reads the PDF's text and lists every resume-sourced profile item (schools,
majors, GPAs, employers, titles, projects, skills, and the numbers in their bullets) that the PDF does not contain.
It never edits anything: the person decides what is right.

Projects whose facts come from elsewhere (a GitHub repository, marked with `source:`) are not expected on the
resume and are skipped.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .agents.profile import CandidateProfile

_DASHES = str.maketrans({"–": "-", "—": "-", "−": "-", "’": "'", "‘": "'", " ": " "})


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.translate(_DASHES).lower().replace(",", "")).strip()


def resume_text(path: str | Path) -> str:
    """Plain text of a PDF ('' when it has none or cannot be read)."""
    try:
        from pypdf import PdfReader

        return "\n".join(p.extract_text() or "" for p in PdfReader(str(path)).pages)
    except Exception:  # noqa: BLE001 - an unreadable PDF simply has no text to compare
        return ""


_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:%|x\b|\+)?")


def _numbers(text: str) -> list[str]:
    out = []
    for m in _NUM.finditer(text):
        n = m.group(0).replace(",", "").replace(" ", "")
        if len(n.rstrip("%x+")) >= 2 or n.endswith("%"):  # single digits ("2 tokenizers") are too common to check
            out.append(n)
    return out


def check(profile: CandidateProfile, text: str) -> dict[str, Any]:
    """{'readable', 'checked', 'missing': [{'kind', 'item'}]} for the resume-sourced profile items."""
    if not text.strip():
        return {"readable": False, "checked": 0, "missing": []}
    hay = _norm(text)
    hay_nums = hay.replace(" ", "")
    items: list[tuple[str, str]] = []
    for e in profile.education:
        items += [("school", e.school), ("major", e.major)]
        if e.gpa:
            items.append(("GPA", str(e.gpa)))
    for x in profile.experience:
        items += [("employer", re.sub(r"\s*\(.*?\)", "", x.company)), ("job title", x.title)]
        items += [("number", n) for b in x.bullets for n in _numbers(b)]
    for pr in profile.projects:
        if pr.source:
            continue
        items.append(("project", pr.name))
        items += [("number", n) for b in pr.bullets for n in _numbers(b)]
    for vals in profile.skills.values():
        items += [("skill", v) for v in vals]
    missing, seen = [], set()
    for kind, item in items:
        if not item or (kind, item) in seen:
            continue
        seen.add((kind, item))
        found = item.replace(",", "") in hay_nums if kind == "number" else _norm(item) in hay
        if not found:
            missing.append({"kind": kind, "item": item})
    return {"readable": True, "checked": len(seen), "missing": missing}

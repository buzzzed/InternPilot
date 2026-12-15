"""Offline responses sourced from the applicant's own project records."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from ..security import sanitize_untrusted, validate_generated_answer
from .profile import ProfileAgent

_BULLETS = re.compile(
    r"(?:please )?(?:provide|list|share|give us) (?:2[-– ](?:to )?3|two to three|two|2) bullet points "
    r"(?:showcasing|demonstrating|highlighting) (?:your )?(?:exceptional ability|technical achievements|"
    r"technical accomplishments)[. !*]*", re.I)
_REPOS = re.compile(r"\b(?:2|two) (?:examples of )?(?:past )?(?:software development )?projects?\b", re.I)


def project_response(pa: ProfileAgent, question: str, context: str = "", *, preview: bool = False) -> str | None:
    """Only copied accomplishments are automatic. Repository visibility needs confirmation."""
    label = " ".join(question.split())
    if sanitize_untrusted(label, 2000)[1]:
        return None
    if _BULLETS.fullmatch(label):
        ranked = pa.retrieve(context[:2000], k=len(pa.chunks), kinds={"project"})
        selected: dict[str, str] = {}
        for _, chunk in ranked:
            if chunk.title in selected:
                continue
            bullet = chunk.text.partition("): ")[2].strip()
            if bullet and not sanitize_untrusted(bullet, 2000)[1]:
                selected[chunk.title] = f"- {chunk.title}: {bullet}"
            if len(selected) == 2:
                break
        if len(selected) != 2:
            return None
        text = "\n".join(selected.values())
    elif preview and _REPOS.search(label) and re.search(r"\bgit(?:hub)?\b", label, re.I):
        links: dict[str, str] = {}
        for p in pa.p.projects:
            if not re.fullmatch(r"https://github\.com/[\w-]+/[\w.-]+/?", p.url, re.I):
                continue
            links[urlsplit(p.url).path.lower().rstrip("/")] = f"{p.name} — {p.url}"
            if len(links) == 2:
                break
        if len(links) != 2:
            return None
        text = "\n".join(links.values())
    else:
        return None
    if sanitize_untrusted(text, 2000)[1] or not validate_generated_answer(text, *pa.contact_allowlists())[0]:
        return None
    return text

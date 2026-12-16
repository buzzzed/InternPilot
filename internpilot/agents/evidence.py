"""Offline responses sourced from the applicant's own project records."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from ..models import Job
from ..security import sanitize_untrusted, validate_generated_answer
from .accomplishments import Context, best_draft, collect, rank
from .profile import ProfileAgent

_BULLETS = re.compile(
    r"(?:please )?(?:provide|list|share|give us) (?:2[-– ](?:to )?3|two to three|two|2) bullet points "
    r"(?:showcasing|demonstrating|highlighting) (?:your )?(?:exceptional ability|technical achievements|"
    r"technical accomplishments)[. !*]*", re.I)
_REPOS = re.compile(r"\b(?:2|two) (?:examples of )?(?:past )?(?:software development )?projects?\b", re.I)


def project_response(pa: ProfileAgent, question: str, context: str = "", *, preview: bool = False,
                     job: Job | None = None, max_words: int = 150, max_chars: int | None = None) -> str | None:
    """Rank verified statements and exact derivations. Repository visibility needs confirmation."""
    label = " ".join(question.split())
    if sanitize_untrusted(label, 2000)[1]:
        return None
    if _BULLETS.fullmatch(label):
        target = job or Job(source="preview", company="", title="", description=context)
        brief = Context.read(target, label)
        rows = collect(pa, target)
        ranked = rank(rows, brief, label)
        # Keep the two-project contract when no accomplishment differentiates the options.
        projects = {p.name for p in pa.p.projects}
        if not brief.role and len(projects) >= 2:
            ranked = [r for r in ranked if r.evidence.title in projects]
        text = best_draft(ranked, brief, min(max_words, pa.p.writing.max_words or max_words), max_chars,
                          bullets=True, count=2)
        if not text:
            return None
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

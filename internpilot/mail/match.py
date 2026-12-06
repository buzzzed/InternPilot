"""Which application an employer email is about.

Candidates are jobs InternPilot has an application for. A company matches when its name appears in the sender, the
subject or the start of the body, or when the sender's domain is the company's own (acme.com for Acme). Among a
company's jobs the posting title decides; with one job at that company there is nothing to decide.

    exact      company and posting title both found
    company    company found and only one job there
    ambiguous  company found, several jobs, the title does not single one out (linked to the most recent)
    none       no company found
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..models import norm, norm_company, norm_title

# First words too common to identify a company on their own ("General" Motors, "Applied" Materials).
_GENERIC = {"general", "united", "american", "national", "applied", "advanced", "digital", "global", "systems",
            "solutions", "international", "first", "capital", "data", "micro", "north", "south", "east", "west",
            "pacific", "atlantic", "texas", "western", "eastern", "northern", "southern", "integrated", "intelligent",
            "precision", "dynamic", "dynamics", "analog", "quantum", "power", "energy", "medical", "health", "bank",
            "group", "labs", "lab", "tech", "technologies", "software", "hardware", "research", "robotics"}


@dataclass
class Match:
    kind: str                     # exact | company | ambiguous | none
    company: str | None = None
    job_id: str | None = None
    application_id: int | None = None
    candidate: dict[str, Any] | None = None


def _words(s: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", norm(s)) + " "


def company_score(company: str, sender_name: str, sender_address: str, subject: str, body: str) -> int:
    key = norm_company(company)
    if not key:
        return 0
    phrase = f" {key} "
    head = _words(f"{sender_name} {subject}")
    domain = (sender_address.rsplit("@", 1)[-1] if "@" in sender_address else "").lower()
    compact = key.replace(" ", "")
    score = 0
    if phrase in head:
        score = max(score, 3)
    if len(compact) >= 3 and re.search(rf"(^|[.@-]){re.escape(compact)}([.-]|$)", domain):
        score = max(score, 3)
    if phrase in _words(body[:4000]):
        score = max(score, 2)
    first = key.split()[0]
    if score == 0 and len(key.split()) > 1 and len(first) >= 5 and first not in _GENERIC and f" {first} " in head:
        score = 1
    return score


def title_found(title: str, subject: str, body: str) -> bool:
    t = norm_title(title)
    if len(t) < 6:
        return False
    hay = _words(f"{subject} {body[:6000]}")
    return f" {re.sub(r'[^a-z0-9]+', ' ', t).strip()} " in hay


def match(candidates: list[dict[str, Any]], sender_name: str, sender_address: str, subject: str, body: str) -> Match:
    """`candidates`: rows with job_id, company, title, application_id, started_at (latest application first)."""
    scored: dict[str, int] = {}
    for c in candidates:
        k = norm_company(c["company"])
        if k and k not in scored:
            scored[k] = company_score(c["company"], sender_name, sender_address, subject, body)
    best = max(scored.values(), default=0)
    if best <= 0:
        return Match("none")
    tops = [k for k, v in scored.items() if v == best]
    if len(tops) > 1:
        # Two companies named equally strongly (a longer name containing a shorter one): prefer the longer name.
        tops.sort(key=len, reverse=True)
        if not tops[0].startswith(tops[1]) and tops[1] not in tops[0]:
            return Match("none")
    key = tops[0]
    jobs = [c for c in candidates if norm_company(c["company"]) == key]
    jobs.sort(key=lambda c: c.get("started_at") or "", reverse=True)
    by_job: dict[str, dict[str, Any]] = {}
    for c in jobs:
        by_job.setdefault(c["job_id"], c)  # latest application per job
    uniq = list(by_job.values())
    titled = [c for c in uniq if title_found(c["title"] or "", subject, body)]
    if len(titled) == 1:
        c = titled[0]
        return Match("exact", c["company"], c["job_id"], c.get("application_id"), c)
    if len(uniq) == 1:
        c = uniq[0]
        return Match("company", c["company"], c["job_id"], c.get("application_id"), c)
    c = (titled or uniq)[0]
    return Match("ambiguous", c["company"], c["job_id"], c.get("application_id"), c)

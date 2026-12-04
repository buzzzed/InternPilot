"""Deterministic context compression for LLM prompts (no model calls).

Postings run 3-12k characters, most of it company boilerplate. The eligibility review only needs the
requirement-bearing lines, and an open-ended answer only needs the few sentences that relate to the
question. Both are extracted here so the LLM sees the minimum relevant context.
"""
from __future__ import annotations

import re

from ..embeddings import similarity

HEADING = re.compile(r"^\W*(requirements?|(minimum|basic|preferred|required) qualifications?|qualifications?|"
                     r"what (you'?ll|you will) (need|bring)|who you are|you (have|are|bring)|eligibility|"
                     r"about you|must[- ]haves?|nice[- ]to[- ]haves?|bonus points|what we'?re looking for|"
                     r"logistics|location|internship details|program details|dates?)\b", re.I)
REQUIREMENT = re.compile(
    r"\b(must|required?|requirements?|qualif\w*|eligib\w*|graduat\w*|degree|pursuing|enrolled|currently|"
    r"bachelor'?s?|master'?s?|ph\.?\s?d|b\.?s\.?|m\.?s\.?|undergrad\w*|sophomore|junior|senior|freshm[ae]n|"
    r"class of|citizen\w*|clearance|authoriz\w*|sponsor\w*|visa|itar|export|gpa|years? of|"
    r"on-?site|in[- ]person|hybrid|remote|relocat\w*|located in|summer|fall|spring|winter|start date|"
    r"duration|weeks?|months?|full[- ]time|part[- ]time|co-?op|experience (with|in)|proficien\w*|"
    r"familiar\w*|knowledge of|skills?|coursework|major)\b", re.I)


BOILERPLATE = re.compile(
    r"(equal (employment )?opportunity|consistent with applicable|reasonable accommodation|criminal histor|"
    r"arrest and conviction|regardless of (race|age|sex)|hourly (range|rate)|salary|compensation|pay range|"
    r"benefits? (include|package)|401\(?k|^#li-|e-?verify|privacy (notice|policy)|recruiting agenc|"
    r"background check|drug[- ]free|pay transparency|we will consider for employment)", re.I)


def _units(text: str) -> list[str]:
    """Lines, with long paragraphs split into sentences."""
    out: list[str] = []
    for line in re.split(r"\n+|(?<=[.!?])\s{2,}|\s*•\s*", text or ""):
        line = line.strip(" \t-–*")
        if not line:
            continue
        if len(line) > 400:
            out.extend(s.strip() for s in re.split(r"(?<=[.!?])\s+", line) if s.strip())
        else:
            out.append(line)
    return out


def requirements_excerpt(description: str, max_chars: int = 2500) -> str:
    """Requirement-bearing lines (plus the headings above them), in original order, capped at max_chars."""
    units = _units(description)
    keep: list[int] = []
    for i, u in enumerate(units):
        if BOILERPLATE.search(u):
            continue
        if REQUIREMENT.search(u) or (HEADING.match(u) and len(u) < 80):
            keep.append(i)
    out, used = [], 0
    for i in keep:
        u = units[i]
        if used + len(u) + 1 > max_chars:
            break
        out.append(u)
        used += len(u) + 1
    return "\n".join(out) if out else (description or "")[:max_chars]


def relevant_excerpt(description: str, query: str, max_chars: int = 1500, lead_chars: int = 300) -> str:
    """The posting's opening (what the role is) plus the sentences most similar to `query`, in order."""
    units = _units(description)
    if sum(len(u) + 1 for u in units) <= max_chars:
        return "\n".join(units)
    lead: list[int] = []
    used = 0
    for i, u in enumerate(units):
        if used + len(u) > lead_chars:
            break
        lead.append(i)
        used += len(u) + 1
    ranked = sorted((i for i in range(len(units)) if i not in lead and not BOILERPLATE.search(units[i])),
                    key=lambda i: similarity(units[i], query),
                    reverse=True)
    chosen = set(lead)
    for i in ranked:
        if used + len(units[i]) + 1 > max_chars:
            continue
        chosen.add(i)
        used += len(units[i]) + 1
    return "\n".join(units[i] for i in sorted(chosen))

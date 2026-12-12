"""The verified employer directory (sources/employers.yaml): employer identity, separate from where its jobs are read.

Each entry is one employer: canonical name, aliases, official domain (used for its logo), careers and university
pages, industry, the engineering fields it typically hires interns in (a browse hint, not a claim of openings), its
monitoring tier, and its job sources. A source is `supported` when InternPilot has a reader for it and it was
verified to answer with listings; unsupported sources (Workday, Avature, Taleo, custom sites) are still recorded, so
the employer appears in the directory with the reason its listings can't be read directly, instead of looking like
an employer with zero internships.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from ..models import norm_company

PATH = Path(__file__).with_name("employers.yaml")


@dataclass
class Source:
    ats: str
    token: str
    supported: bool
    domain: str = ""          # eightfold API domain
    verified: str = ""


@dataclass
class Employer:
    name: str
    aliases: list[str] = field(default_factory=list)
    domain: str = ""
    careers_url: str = ""
    university_url: str = ""
    industry: str = "other"
    disciplines: list[str] = field(default_factory=list)
    tier: str = "standard"
    sources: list[Source] = field(default_factory=list)
    limitations: str = ""

    @property
    def supported(self) -> list[Source]:
        return [s for s in self.sources if s.supported]

    @property
    def platform(self) -> str:
        """The recruiting platform(s) as text, e.g. 'greenhouse' or 'workday (unsupported)'."""
        return ", ".join(s.ats + ("" if s.supported else " (unsupported)") for s in self.sources) or "unknown"


def _source(d: dict[str, Any]) -> Source:
    return Source(ats=str(d.get("ats") or "").strip(), token=str(d.get("token") or "").strip(),
                  supported=bool(d.get("supported", True)), domain=str(d.get("domain") or ""),
                  verified=str(d.get("verified") or ""))


@lru_cache(maxsize=4)
def _load(path: str, mtime: float) -> tuple[Employer, ...]:
    raw = yaml.safe_load(Path(path).read_text()) or []
    out = []
    for d in raw:
        if not isinstance(d, dict) or not d.get("name"):
            continue
        out.append(Employer(
            name=str(d["name"]).strip(), aliases=[str(a) for a in (d.get("aliases") or [])],
            domain=str(d.get("domain") or "").lower().strip(), careers_url=str(d.get("careers_url") or ""),
            university_url=str(d.get("university_url") or ""), industry=str(d.get("industry") or "other"),
            disciplines=[str(x) for x in (d.get("disciplines") or [])], tier=str(d.get("tier") or "standard"),
            sources=[_source(s) for s in (d.get("sources") or []) if isinstance(s, dict)],
            limitations=str(d.get("limitations") or "")))
    return tuple(out)


def load(path: Path | None = None) -> tuple[Employer, ...]:
    p = path or PATH
    if not p.exists():
        return ()
    return _load(str(p), p.stat().st_mtime)


def alias_index(path: Path | None = None) -> dict[str, str]:
    """norm_company(name or alias) → canonical name."""
    idx: dict[str, str] = {}
    for e in load(path):
        for n in (e.name, *e.aliases):
            k = norm_company(n)
            if k:
                idx.setdefault(k, e.name)
    return idx


def canonical(company: str, idx: dict[str, str] | None = None) -> str:
    """The directory's name for a company as a posting states it ("Space Exploration Technologies Corp" → SpaceX)."""
    idx = alias_index() if idx is None else idx
    return idx.get(norm_company(company), company)


def find(query: str, path: Path | None = None) -> list[Employer]:
    """Directory employers whose name or alias contains every word of the query."""
    words = [w for w in re.findall(r"[a-z0-9&]+", (query or "").lower()) if w not in {"inc", "corp", "the"}]
    if not words:
        return []
    out = []
    for e in load(path):
        hay = " ".join([e.name, *e.aliases]).lower()
        if all(w in hay for w in words):
            out.append(e)
    return out

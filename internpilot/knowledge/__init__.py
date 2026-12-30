"""Engineering knowledge for matching, loaded from engineering.yaml (data, not code).

Everything here is about postings and fields, never about one candidate: which skills a text names (with aliases
folded to one canonical name), which skills are related (transferable, never claimed), which fields a job title or
description belongs to, which fields a degree name means, and which majors a posting asks for and whether it says
"or a related field".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Any

import yaml

from .phrases import PhraseScanner
from .phrases import phrase_rx as _rx

PATH = Path(__file__).with_name("engineering.yaml")
_LIST_CTX = r"(?:^|[,(/:;•]\s*|\b(?:in|and|or|with|using)\s+){s}(?=\s*[,)/;.]|\s+(?:and|or)\b|\s*$)"
ENGINEERING_DISCIPLINES = frozenset({
    "computer", "electrical", "mechanical", "aerospace", "civil", "environmental", "chemical", "biomedical",
    "industrial", "manufacturing", "materials", "nuclear", "petroleum", "agricultural", "robotics"})
STEM_DISCIPLINES = ENGINEERING_DISCIPLINES | {"software", "data_science", "mathematics"}


@dataclass
class Discipline:
    key: str
    label: str
    majors: list[str]
    related: list[str]
    roles: list[str]
    keywords: list[str]


@dataclass
class Skill:
    name: str
    aliases: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    disciplines: list[str] = field(default_factory=list)
    ambiguous: bool = False
    fundamental: bool = False


@dataclass
class MajorRequirement:
    disciplines: set[str]        # fields the posting names
    related_ok: bool             # "...or a related field" / "or equivalent"
    broad: str                   # "engineering" | "stem" | "" (any engineering / any technical degree)
    required: bool               # stated as a requirement (vs preferred)
    text: str = ""


class Knowledge:
    def __init__(self, raw: dict[str, Any]):
        self.disciplines = {k: Discipline(k, v.get("label", k), [m.lower() for m in v.get("majors", [])],
                                          list(v.get("related", [])), [r.lower() for r in v.get("roles", [])],
                                          [w.lower() for w in v.get("keywords", [])])
                            for k, v in (raw.get("disciplines") or {}).items()}
        self.areas = {k: {"discipline": v.get("discipline", ""), "words": [w.lower() for w in v.get("words", [])]}
                      for k, v in (raw.get("areas") or {}).items()}
        self.skills: dict[str, Skill] = {}
        for name, v in (raw.get("skills") or {}).items():
            v = v or {}
            self.skills[name.lower()] = Skill(name.lower(), [a.lower() for a in v.get("aliases", [])],
                                              [r.lower() for r in v.get("related", [])],
                                              list(v.get("disciplines", [])), bool(v.get("ambiguous")),
                                              bool(v.get("fundamental")))
        # alias -> canonical
        self.canon: dict[str, str] = {}
        for s in self.skills.values():
            self.canon.setdefault(s.name, s.name)
            for a in s.aliases:
                self.canon.setdefault(a, s.name)

    # ------------------------------------------------------------------ skills
    @cached_property
    def _phrases(self) -> list[tuple[str, re.Pattern, bool]]:
        """(canonical name, regex, ambiguous) per phrase, for callers that need the match itself."""
        out = []
        for phrase, name in sorted(self.canon.items(), key=lambda x: -len(x[0])):
            out.append((name, _rx(phrase), self.skills[name].ambiguous and phrase == name))
        return out

    @cached_property
    def _skill_scanner(self) -> PhraseScanner:
        return PhraseScanner(self.canon)

    @cached_property
    def _field_scanner(self) -> PhraseScanner:
        return PhraseScanner(w for d in self.disciplines.values() for w in d.roles + d.keywords)

    def canonical(self, skill: str) -> str:
        s = (skill or "").lower().strip()
        return self.canon.get(s, s)

    def skills_in(self, text: str, extra: set[str] | frozenset[str] = frozenset()) -> set[str]:
        """Canonical skills a text names. `extra`: phrases outside the vocabulary (a candidate's own uncommon
        skills, e.g. "LabVIEW FPGA", "Ladder Logic for Siemens S7") matched as written."""
        t = text or ""
        found: set[str] = set()
        for phrase in self._skill_scanner.find(t):
            name = self.canon[phrase]
            if name in found:
                continue
            ambiguous = self.skills[name].ambiguous and phrase == name
            if ambiguous and not re.search(_LIST_CTX.format(s=re.escape(name)), t, re.I | re.M):
                continue
            found.add(name)
        for phrase in extra:
            p = phrase.lower().strip()
            if len(p) >= 3 and p not in self.canon and _rx(p).search(t):
                found.add(p)
        return found

    def related_to(self, skill: str) -> set[str]:
        """Skills related to this one, both directions (FPGA ~ Verilog, SolidWorks ~ CATIA, GPIO ~ embedded)."""
        s = self.canonical(skill)
        out = set(self.skills[s].related) if s in self.skills else set()
        out |= {o.name for o in self.skills.values() if s in o.related}
        return {self.canonical(x) for x in out} - {s}

    def implied(self, skill: str) -> set[str]:
        """What evidence of a skill directly shows (an alias folded in, and TypeScript -> JavaScript-style
        containment, kept small and explicit)."""
        return {self.canonical(x) for x in IMPLIES.get(self.canonical(skill), set())}

    def fundamentals(self) -> set[str]:
        return {s.name for s in self.skills.values() if s.fundamental}

    # ------------------------------------------------------------------ fields
    @lru_cache(maxsize=4096)  # noqa: B019 - one Knowledge per process
    def disciplines_of_major(self, major: str) -> frozenset[str]:
        """Fields a degree name means: "Mechanical Engineering" -> {mechanical}; "Electrical and Computer
        Engineering" -> {electrical, computer}; "Computer Science" -> {software}."""
        m = (major or "").lower()
        if not m.strip():
            return frozenset()
        hits = {k for k, d in self.disciplines.items() if any(_rx(x).search(m) for x in d.majors)}
        if not hits:
            words = re.sub(r"\b(engineering|science|technology|and|of|b\.?s\.?|m\.?s\.?|bachelor|master)\b", " ", m)
            for k, d in self.disciplines.items():
                if any(w and len(w) > 3 and w in words.split() for x in d.majors for w in x.split()[:1]):
                    hits.add(k)
        return frozenset(hits)

    def related_disciplines(self, keys: set[str] | frozenset[str]) -> set[str]:
        out: set[str] = set()
        for k in keys:
            if k in self.disciplines:
                out |= set(self.disciplines[k].related)
        for k, d in self.disciplines.items():  # relations hold both ways
            if set(d.related) & set(keys):
                out.add(k)
        return out - set(keys)

    def job_disciplines(self, title: str, text: str = "") -> dict[str, float]:
        """Fields a job belongs to, with strength: 1.0 named in the title, up to 0.6 from the description."""
        t = f" {(title or '').lower()} "
        body = (text or "").lower()[:6000]
        in_title, in_body = self._field_scanner.find(t), self._field_scanner.find(body)
        out: dict[str, float] = {}
        for k, d in self.disciplines.items():
            if any(r in in_title for r in d.roles):
                out[k] = 1.0
                continue
            n = sum(1 for w in d.keywords + d.roles if w in in_body)
            if n >= 2:
                out[k] = min(0.6, 0.2 * n)
        return out

    def area_words(self, area: str) -> list[str]:
        a = self.areas.get(area)
        if a:
            return a["words"]
        d = self.disciplines.get(area)
        if d:
            return d.roles
        return [area.replace("_", " ").lower()]

    def area_discipline(self, area: str) -> str:
        if area in self.areas:
            return self.areas[area]["discipline"]
        return area if area in self.disciplines else ""

    # ------------------------------------------------------------------ majors a posting asks for
    _DEG = re.compile(r"(?:degree|major|majoring|pursuing|studying|enrolled|bachelor'?s?|b\.?s\.?|master'?s?|"
                      r"student|program)\b[^.\n;]{0,180}", re.I)

    def required_majors(self, req_text: str, pref_text: str = "") -> MajorRequirement | None:
        """The fields a posting asks students to study, from its required section (else its preferred one)."""
        for section, required in ((req_text, True), (pref_text, False)):
            for m in self._DEG.finditer(section or ""):
                span = m.group(0).lower()
                found = {k for k, d in self.disciplines.items()
                         if any(_rx(x).search(span) for x in d.majors) or
                         any(_rx(x).search(span) for x in (d.label.lower(),))}
                # bare field words in a list: "in Mechanical, Aerospace, or Civil Engineering"
                if re.search(r"engineering", span):
                    for k, d in self.disciplines.items():
                        stem = d.majors[0].split()[0] if d.majors else ""
                        if stem and len(stem) > 3 and re.search(rf"\b{re.escape(stem)}\b", span):
                            found.add(k)
                related = bool(re.search(r"related (field|discipline|technical|engineering|area|major)|or equivalent|"
                                         r"similar (field|discipline)|or other (engineering|technical)", span))
                broad = ""
                if re.search(r"\b(any|all|an?) (engineering|technical) (discipline|field|major|degree)|"
                             r"engineering (discipline|degree|program|major)s?\b|\bin engineering\b", span):
                    broad = "engineering"
                if re.search(r"\bstem\b|science, technology, engineering|technical (field|discipline|degree)|"
                             r"quantitative (field|discipline)", span):
                    broad = "stem"
                if found or broad:
                    return MajorRequirement(found, related, broad, required, span.strip()[:160])
        return None


# Evidence of one skill that directly shows another (containment, not similarity).
IMPLIES: dict[str, set[str]] = {
    "typescript": {"javascript"}, "c++": {"c"}, "react native": {"react"}, "fastapi": {"rest"},
    "llm agents": {"llm", "agents"}, "rag": {"llm"}, "raspberry pi": {"linux"}, "verilog": {"digital design"},
    "systemverilog": {"verilog"}, "fpga": {"digital design"}, "civil 3d": {"autocad"}, "aspen hysys": {"process simulation"},
    "aspen plus": {"process simulation"}, "simulink": {"matlab"}, "ansys": {"finite element analysis"},
    "abaqus": {"finite element analysis"}, "sap2000": {"structural analysis"}, "etabs": {"structural analysis"},
    "six sigma": {"statistical process control"}, "plc programming": {"control systems"},
}


@lru_cache(maxsize=1)
def _load(mtime: float) -> Knowledge:
    return Knowledge(yaml.safe_load(PATH.read_text()) or {})


def kb() -> Knowledge:
    return _load(PATH.stat().st_mtime)

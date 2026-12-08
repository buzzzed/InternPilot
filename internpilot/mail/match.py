"""Which company and internship an employer email is about.

Candidates are jobs InternPilot applied to (its application history), then other jobs you kept (queued, filled,
submitted elsewhere). A job is "real" when the employer actually received something: a live (not dry-run) attempt,
or it is marked submitted. Dry runs never reach the employer, so they never explain an email on their own.
Signals, strongest first:

    posting   the posting's own job ID or link appears in the email (Greenhouse/Lever/Ashby IDs, Workday R-numbers)
    company   the company's name in the sender or subject, its own email domain (acme.com for Acme), or its ATS
              tenant in the sender or a link (acme@myworkday.com, boards.greenhouse.io/acme)
    title     the posting title in the subject or body, tolerant of "Engineer"/"Engineering", season and year

    exact      the posting is identified (its ID/link, or its title among that company's jobs)
    company    the company is identified and it has exactly one real application
    ambiguous  the company is identified but no single application is (several, or none InternPilot sent); the
               email is shown with the company and is not linked to a job
    none       no company found
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from ..models import norm, norm_company, norm_title

# First words too common to identify a company on their own ("General" Motors, "Applied" Materials).
_GENERIC = {"general", "united", "american", "national", "applied", "advanced", "digital", "global", "systems",
            "solutions", "international", "first", "capital", "data", "micro", "north", "south", "east", "west",
            "pacific", "atlantic", "texas", "western", "eastern", "northern", "southern", "integrated", "intelligent",
            "precision", "dynamic", "dynamics", "analog", "quantum", "power", "energy", "medical", "health", "bank",
            "group", "labs", "lab", "tech", "technologies", "software", "hardware", "research", "robotics"}
# Words every internship title shares: they say nothing about which posting this is.
_TITLE_NOISE = {"intern", "interns", "internship", "co", "op", "coop", "student", "summer", "fall", "spring", "winter",
                "the", "and", "of", "for", "a", "an", "to", "in", "at", "i", "ii", "iii", "us", "usa", "remote",
                "hybrid", "onsite", "new", "grad", "undergraduate", "graduate", "program", "position", "role"}
_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


@dataclass
class Match:
    kind: str                     # exact | company | ambiguous | none
    company: str | None = None
    job_id: str | None = None
    application_id: int | None = None
    candidate: dict[str, Any] | None = None
    signals: list[str] = field(default_factory=list)


def _words(s: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", norm(s)) + " "


def _stem(t: str) -> str:
    for suf in ("ering", "ing", "ers", "er", "s"):
        if len(t) > len(suf) + 3 and t.endswith(suf):
            return t[: -len(suf)]
    return t


def title_tokens(title: str) -> set[str]:
    toks = re.sub(r"[^a-z0-9]+", " ", norm_title(title)).split()
    return {_stem(t) for t in toks if t not in _TITLE_NOISE and not t.isdigit() and len(t) > 1}


# A role named in an email: capitalised words ending in Intern / Internship / Co-op ("our Ground Software Intern role").
_W = r"(?:[A-Z][\w&+/.'-]*|of|and|&|-|,|\(|\))"
_ROLE = re.compile(rf"({_W}(?:\s+{_W}){{0,8}}\s+(?:Intern|Internship|Co-?op)s?)\b")


def named_roles(subject: str, body: str) -> list[set[str]]:
    """Title tokens of each role the email names (generic ones like "Summer Internship" are left out)."""
    out = []
    for m in _ROLE.finditer(f"{subject}\n{body[:4000]}"):
        toks = title_tokens(m.group(1))
        if toks and toks not in out:
            out.append(toks)
    return out


def posting_ids(apply_url: str | None, url: str | None, external_id: str | None) -> tuple[set[str], set[str]]:
    """(job IDs that name this exact posting, ATS tenant slugs that name the company) from its links."""
    ids: set[str] = set()
    slugs: set[str] = set()
    if external_id and len(external_id) >= 5 and not external_id.isalpha():
        ids.add(external_id.lower())
    for u in (apply_url, url):
        if not u:
            continue
        p = urlparse(u)
        host, parts = p.netloc.lower(), [x for x in p.path.split("/") if x]
        if "greenhouse.io" in host and parts:
            slugs.add(parts[0].lower())
            ids.update(x for x in parts if x.isdigit() and len(x) >= 6)
            m = re.search(r"gh_jid=(\d{6,})", p.query)
            if m:
                ids.add(m.group(1))
        elif host.endswith(("lever.co", "ashbyhq.com")) and parts:
            slugs.add(parts[0].lower())
            ids.update(x.lower() for x in parts[1:] if re.fullmatch(r"[0-9a-f-]{20,}", x, re.I))
        elif "myworkdayjobs.com" in host:
            slugs.add(host.split(".")[0])
            m = re.search(r"_((?:JR|R|REQ)[-_]?\d{3,})", p.path, re.I)
            if m:
                ids.add(m.group(1).lower())
        elif "icims.com" in host:
            slugs.add(host.split(".")[0].removeprefix("careers-"))
            m = re.search(r"/jobs/(\d{3,})", p.path)
            if m:
                ids.add(m.group(1))
    return ids, {s for s in slugs if len(s) >= 3 and s not in {"jobs", "boards", "job-boards", "embed"}}


class Matcher:
    """Built once per sync from the candidate rows, then asked about each email."""

    def __init__(self, candidates: list[dict[str, Any]]):
        self.by_company: dict[str, list[dict[str, Any]]] = {}
        self.slugs: dict[str, str] = {}      # ATS tenant -> company key
        self.ids: dict[str, dict[str, Any]] = {}
        for c in candidates:
            key = norm_company(c.get("company"))
            if not key:
                continue
            lst = self.by_company.setdefault(key, [])
            if any(x["job_id"] == c["job_id"] for x in lst):
                continue  # the latest application per job only (candidates arrive newest first)
            c = {**c, "_tokens": title_tokens(c.get("title") or "")}
            lst.append(c)
            ids, slugs = posting_ids(c.get("apply_url"), c.get("url"), c.get("external_id"))
            for i in ids:
                self.ids.setdefault(i, c)
            for s in slugs:
                self.slugs.setdefault(s, key)

    # ------------------------------------------------------------------ signals
    def company_score(self, key: str, sender_name: str, sender_address: str, subject: str, body: str,
                      links: list[str]) -> int:
        phrase = f" {key} "
        head = _words(f"{sender_name} {subject}")
        local, _, domain = sender_address.lower().partition("@")
        compact = key.replace(" ", "")
        score = 0
        if phrase in head:
            score = 3
        for k in {compact, key.replace(" ", "-")}:
            if len(k) >= 3 and (re.search(rf"(^|[.-]){re.escape(k)}([.-]|$)", domain) or local == k):
                score = 3
        if score < 3 and any(self.slugs.get(s) == key for s in _tenants(local, links)):
            score = 3
        if score < 2 and len(compact) >= 4 and phrase in _words(body[:4000]):
            score = 2
        first = key.split()[0]
        if score == 0 and len(key.split()) > 1 and len(first) >= 5 and first not in _GENERIC and f" {first} " in head:
            score = 1
        return score

    @staticmethod
    def title_found(c: dict[str, Any], subject: str, body: str) -> bool:
        toks = c["_tokens"]
        if len(toks) < 1:
            return False
        hay = {_stem(t) for t in re.sub(r"[^a-z0-9]+", " ", norm(f"{subject} {body[:6000]}")).split()}
        return toks <= hay

    # ------------------------------------------------------------------ decision
    def match(self, sender_name: str, sender_address: str, subject: str, body: str) -> Match:
        links = _URL.findall(body)
        # 1. The posting's own ID or link (one token set per email, so thousands of postings cost one pass).
        tokens = set(re.findall(r"[0-9a-z][0-9a-z_-]*[0-9a-z]", f"{subject} {body}".lower()))
        hits = {id(c): c for jid, c in self.ids.items() if jid in tokens}
        if len(hits) == 1:
            c = next(iter(hits.values()))
            return Match("exact", c["company"], c["job_id"], c.get("application_id"), c, ["posting id"])
        # 2. The company.
        scored = {k: self.company_score(k, sender_name, sender_address, subject, body, links) for k in self.by_company}
        best = max(scored.values(), default=0)
        if best <= 0:
            return Match("none")
        tops = sorted((k for k, v in scored.items() if v == best), key=len, reverse=True)
        if len(tops) > 1 and not all(t in tops[0] for t in tops[1:]):
            return Match("none", signals=[f"several companies named: {len(tops)}"])
        key = tops[0]
        jobs = self.by_company[key]
        real = [c for c in jobs if c.get("real", bool(c.get("application_id")))]
        applied = [c for c in jobs if c.get("application_id")]
        # 3. The posting title among that company's jobs (real applications first, then any attempt, then any job).
        for pool in (real, applied, jobs):
            titled = [c for c in pool if self.title_found(c, subject, body)]
            if len(titled) > 1:  # "Hardware Intern" and "Senior Hardware Intern": the most specific title wins
                most = max(len(c["_tokens"]) for c in titled)
                titled = [c for c in titled if len(c["_tokens"]) == most]
            if len(titled) == 1:
                c = titled[0]
                return Match("exact", c["company"], c["job_id"], c.get("application_id"), c, ["company", "title"])
        if len(real) == 1:
            c = real[0]
            roles = named_roles(subject, body)
            if roles and not any(r <= c["_tokens"] or c["_tokens"] <= r for r in roles):
                # The email names a role, and it isn't this application's: a role applied to some other way.
                return Match("ambiguous", c["company"], signals=["company", "names another role"])
            return Match("company", c["company"], c["job_id"], c.get("application_id"), c, ["company"])
        return Match("ambiguous", jobs[0]["company"], signals=["company", f"{len(real)} real applications there"])


def _tenants(local: str, links: list[str]) -> set[str]:
    out = {local} if local else set()
    for u in links[:50]:
        p = urlparse(u)
        host, parts = p.netloc.lower(), [x for x in p.path.split("/") if x]
        if "greenhouse.io" in host or host.endswith(("lever.co", "ashbyhq.com")):
            if parts:
                out.add(parts[0].lower())
        elif "myworkday" in host or "icims.com" in host:
            out.add(host.split(".")[0].removeprefix("careers-"))
    return out


def match(candidates: list[dict[str, Any]], sender_name: str, sender_address: str, subject: str, body: str) -> Match:
    """One-off convenience (tests); a sync builds one Matcher and reuses it."""
    return Matcher(candidates).match(sender_name, sender_address, subject, body)

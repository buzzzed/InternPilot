"""Async readers for employers' own public job-board APIs, used by the discovery engine.

Each reader lists one employer's board, keeps internship titles, and fetches full details only for postings that are
new or changed since InternPilot last saw them (`known`), so an hourly sync of a quiet board costs one small request.

* Greenhouse Job Board API  https://developers.greenhouse.io/job-board.html
* Lever Postings API        https://github.com/lever/postings-api
* Ashby Job Posting API     https://developers.ashbyhq.com/docs/public-job-posting-api
* SmartRecruiters Posting API https://developers.smartrecruiters.com/docs/posting-api

Everything stored comes from the API response: no field is guessed. A fact the source doesn't give stays empty.
Workday is not read here: its career sites answer automated clients with a bot-protection page, and InternPilot does
not work around such protections (Workday postings arrive through the community list, with their direct links).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from ..models import Job
from ..security import html_to_text
from .base import canonical_url, detect_ats, parse_time

UA = {"User-Agent": "InternPilot/0.2 (personal internship search; public job-board APIs)"}
API_ATS = ("greenhouse", "lever", "ashby", "smartrecruiters")

_SEASON = re.compile(r"\b(summer|fall|autumn|winter|spring)\s*[-'’]?\s*(20\d\d)\b", re.I)
_PAY = re.compile(r"\$\s?\d[\d,]*(?:\.\d\d)?\s?(?:k\b)?\s?(?:-|–|to)\s?\$?\s?\d[\d,]*(?:\.\d\d)?\s?(?:k\b)?"
                  r"(?:\s?(?:/|per)\s?(?:hour|hr|year|yr|month|week))?", re.I)


@dataclass
class Board:
    ats: str
    token: str
    name: str = ""


@dataclass
class BoardResult:
    jobs: list[Job] = field(default_factory=list)         # new or changed postings, with full details
    unchanged: list[str] = field(default_factory=list)    # external ids still open whose content didn't change
    postings: int = 0                                     # everything on the board (all roles)
    company: str = ""                                     # the employer's name as the board states it


_SEASON_IN_TEXT = re.compile(_SEASON.pattern + r"\s+(?:intern|internship|internships|co-?op|program|cohort)\b", re.I)


def season_of(title: str, description: str = "") -> str:
    """The internship's term as the posting states it: from the title, or from the description only when it is
    written as a term ("Summer 2027 internship"), never from dates like "graduating Fall 2026"."""
    m = _SEASON.search(title or "") or _SEASON_IN_TEXT.search(description or "")
    if not m:
        return ""
    s = m.group(1).capitalize()
    return f"{'Fall' if s == 'Autumn' else s} {m.group(2)}"


def pay_stated(text: str) -> str:
    """Pay exactly as written in the posting (first range), or ''."""
    m = _PAY.search(text or "")
    return re.sub(r"\s+", " ", m.group(0)).strip() if m else ""


def workplace_of(stated: str | None, location: str) -> str:
    s = (stated or "").lower().replace("-", "").replace("_", "")
    if s in {"remote", "hybrid", "onsite"}:
        return s
    loc = (location or "").lower()
    if "hybrid" in loc:
        return "hybrid"
    if re.search(r"\bremote\b", loc):
        return "remote"
    return ""


def _newer(source_iso: str | None, ours: datetime | None) -> bool:
    if ours is None:
        return True
    t = parse_time(source_iso)
    return t is not None and t > ours


async def _get(client: httpx.AsyncClient, url: str, **params: Any) -> Any:
    r = await client.get(url, params=params or None)
    r.raise_for_status()
    return r.json()


# --------------------------------------------------------------------------- Greenhouse
async def greenhouse(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                     ) -> BoardResult:
    base = f"https://boards-api.greenhouse.io/v1/boards/{b.token}"
    data = await _get(client, f"{base}/jobs")
    out = BoardResult(postings=len(data.get("jobs", [])))
    for j in data.get("jobs", []):
        title = (j.get("title") or "").strip()
        if not wanted.search(title):
            continue
        ext = str(j.get("id"))
        out.company = j.get("company_name") or out.company
        if ext in known and not _newer(j.get("updated_at"), known[ext]):
            out.unchanged.append(ext)
            continue
        d = await _get(client, f"{base}/jobs/{ext}", pay_transparency="true")
        url = d.get("absolute_url") or j.get("absolute_url", "")
        loc = (d.get("location") or {}).get("name", "") or (j.get("location") or {}).get("name", "")
        desc = html_to_text(d.get("content", ""))
        pay = ""
        for rng in d.get("pay_input_ranges") or []:
            lo, hi, cur = rng.get("min_cents"), rng.get("max_cents"), rng.get("currency_type") or ""
            if lo and hi:
                pay = f"{cur} {lo / 100:,.2f} – {hi / 100:,.2f}".strip() + (f" ({rng['title']})" if rng.get("title") else "")
                break
        out.jobs.append(Job(
            source=f"greenhouse:{b.token}", external_id=ext, company=d.get("company_name") or out.company or b.name,
            title=title, location=loc, remote=workplace_of(None, loc) == "remote", description=desc, url=url,
            apply_url=canonical_url(url), posted_at=parse_time(d.get("first_published") or j.get("first_published")),
            ats=detect_ats(url),  # an employer-hosted page keeps "custom", as before (the agent opens that page)
            season=season_of(title, desc), compensation=pay or pay_stated(desc), workplace=workplace_of(None, loc)))
    return out


# --------------------------------------------------------------------------- Lever
async def lever(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                ) -> BoardResult:
    try:
        data = await _get(client, f"https://api.lever.co/v0/postings/{b.token}", mode="json")
    except httpx.HTTPStatusError as e:
        if e.response.status_code != 404:
            raise
        data = await _get(client, f"https://api.eu.lever.co/v0/postings/{b.token}", mode="json")
    out = BoardResult(postings=len(data))
    for j in data:
        title = (j.get("text") or "").strip()
        if not wanted.search(title):
            continue
        cats = j.get("categories") or {}
        desc = j.get("descriptionPlain") or html_to_text(j.get("description", ""))
        for lst in j.get("lists", []) or []:
            desc += f"\n{lst.get('text', '')}\n" + html_to_text(lst.get("content", ""))
        desc = (desc + "\n" + (j.get("additionalPlain") or "")).strip()
        url = j.get("hostedUrl", "")
        loc = cats.get("location", "") or ", ".join(cats.get("allLocations", []) or [])
        sal = j.get("salaryRange") or {}
        pay = (f"{sal.get('currency', '')} {sal['min']:,} – {sal['max']:,} {sal.get('interval', '')}".strip()
               if sal.get("min") and sal.get("max") else "")
        out.jobs.append(Job(
            source=f"lever:{b.token}", external_id=j.get("id", ""), company=b.name or b.token, title=title,
            location=loc, remote=(j.get("workplaceType") == "remote") or "remote" in loc.lower(), description=desc,
            url=url, apply_url=canonical_url(j.get("applyUrl") or url), posted_at=parse_time(j.get("createdAt")),
            ats="lever", season=season_of(title, desc), compensation=pay or pay_stated(desc),
            workplace=workplace_of(j.get("workplaceType"), loc)))
    return out


# --------------------------------------------------------------------------- Ashby
async def ashby(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                ) -> BoardResult:
    data = await _get(client, f"https://api.ashbyhq.com/posting-api/job-board/{b.token}", includeCompensation="true")
    out = BoardResult(postings=len(data.get("jobs", [])))
    for j in data.get("jobs", []):
        title = (j.get("title") or "").strip()
        if not j.get("isListed", True) or not wanted.search(title):
            continue
        url = j.get("jobUrl", "")
        loc = j.get("location", "") or ""
        desc = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", ""))
        comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
        out.jobs.append(Job(
            source=f"ashby:{b.token}", external_id=j.get("id", ""), company=b.name or b.token, title=title,
            location=loc, remote=bool(j.get("isRemote")), description=desc, url=url,
            apply_url=canonical_url(j.get("applyUrl") or url), posted_at=parse_time(j.get("publishedAt")), ats="ashby",
            season=season_of(title, desc), compensation=comp or pay_stated(desc),
            workplace=workplace_of(j.get("workplaceType"), loc) or ("remote" if j.get("isRemote") else "")))
    return out


# --------------------------------------------------------------------------- SmartRecruiters
async def smartrecruiters(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                          ) -> BoardResult:
    base = f"https://api.smartrecruiters.com/v1/companies/{b.token}/postings"
    out = BoardResult()
    offset = 0
    while True:  # the API filters by keyword; titles are still checked below
        page = await _get(client, base, q="intern", limit=100, offset=offset)
        out.postings = page.get("totalFound", 0)
        content = page.get("content") or []
        for j in content:
            title = (j.get("name") or "").strip()
            if not wanted.search(title):
                continue
            ext = str(j.get("id"))
            out.company = (j.get("company") or {}).get("name") or out.company
            if ext in known and not _newer(j.get("releasedDate"), known[ext]):
                out.unchanged.append(ext)
                continue
            d = await _get(client, f"{base}/{ext}")
            sec = ((d.get("jobAd") or {}).get("sections") or {})
            desc = "\n\n".join(html_to_text((sec.get(k) or {}).get("text", "")) for k in
                               ("companyDescription", "jobDescription", "qualifications", "additionalInformation")).strip()
            locd = d.get("location") or j.get("location") or {}
            loc = locd.get("fullLocation") or ", ".join(x for x in (locd.get("city"), locd.get("region"),
                                                                    (locd.get("country") or "").upper()) if x)
            wp = "remote" if locd.get("remote") else "hybrid" if locd.get("hybrid") else ""
            url = d.get("postingUrl") or f"https://jobs.smartrecruiters.com/{b.token}/{ext}"
            out.jobs.append(Job(
                source=f"smartrecruiters:{b.token}", external_id=ext, company=out.company or b.name or b.token,
                title=title, location=loc, remote=wp == "remote", description=desc, url=url,
                apply_url=canonical_url(d.get("applyUrl") or url), posted_at=parse_time(j.get("releasedDate")),
                ats="smartrecruiters", season=season_of(title, desc), compensation=pay_stated(desc), workplace=wp))
        offset += len(content)
        if not content or offset >= out.postings or offset >= 500:
            return out


READERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "smartrecruiters": smartrecruiters}

# Board ids in employers' own application links (what the employer directory is grown from).
BOARD_PATTERNS = [
    ("greenhouse", re.compile(r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_app\?for=)?([A-Za-z0-9_-]+)", re.I)),
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"jobs(?:\.eu)?\.lever\.co/([A-Za-z0-9_.-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)", re.I)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)", re.I)),
]
_NOT_BOARDS = {"embed", "jobs", "job", "v1", "oauth", "api", "careers", "search"}


def board_from_url(url: str) -> Board | None:
    """The employer board an application link belongs to, if it is on an ATS with a public API."""
    for ats, rx in BOARD_PATTERNS:
        if m := rx.search(url or ""):
            token = m.group(1)
            if token.lower() in _NOT_BOARDS:
                continue
            return Board(ats, token)
    return None

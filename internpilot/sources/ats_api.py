"""Async readers for employers' own public job-board APIs, used by the discovery engine.

Each reader lists one employer's board, keeps internship titles, and fetches full details only for postings that are
new or changed since InternPilot last saw them (`known`), so an hourly sync of a quiet board costs one small request.

* Greenhouse Job Board API  https://developers.greenhouse.io/job-board.html
* Lever Postings API        https://github.com/lever/postings-api
* Ashby Job Posting API     https://developers.ashbyhq.com/docs/public-job-posting-api
* SmartRecruiters Posting API https://developers.smartrecruiters.com/docs/posting-api
* Eightfold career sites     <host>/api/pcsx/search and /api/pcsx/position_details (the JSON behind an employer's
  own careers page, e.g. apply.careers.microsoft.com; robots.txt allows it). Paced per host; 429s are waited out.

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

# Keyword searches for sources that search server-side (each one is a separate query).
SEARCH_QUERIES = ("intern", "co-op", "student")

UA = {"User-Agent": "InternPilot/0.2 (personal internship search; public job-board APIs)"}
API_ATS = ("greenhouse", "lever", "ashby", "smartrecruiters", "eightfold", "amazon", "apple", "google", "jibe",
           "oracle_hcm", "workable", "janestreet")

_SEASON = re.compile(r"\b(summer|fall|autumn|winter|spring)\s*[-'’]?\s*(20\d\d)\b", re.I)
_PAY = re.compile(r"\$\s?\d[\d,]*(?:\.\d\d)?\s?(?:k\b)?\s?(?:-|–|to)\s?\$?\s?\d[\d,]*(?:\.\d\d)?\s?(?:k\b)?"
                  r"(?:\s?(?:/|per)\s?(?:hour|hr|year|yr|month|week))?", re.I)


@dataclass
class Board:
    ats: str
    token: str
    name: str = ""
    etag: str = ""          # validator from the last full read of the board's list (conditional request)


@dataclass
class BoardResult:
    jobs: list[Job] = field(default_factory=list)         # new or changed postings, with full details
    unchanged: list[str] = field(default_factory=list)    # external ids still open whose content didn't change
    postings: int = 0                                     # everything on the board (all roles)
    company: str = ""                                     # the employer's name as the board states it
    etag: str = ""                                        # the list's validator, for the next conditional read
    not_modified: bool = False                            # the list is unchanged since `Board.etag` (HTTP 304)
    partial: bool = False                                 # the source can't be read completely (e.g. robots.txt)


def season_of(title: str, description: str = "") -> str:
    """The internship's term as the posting states it (see classify.season_of)."""
    from ..classify import season_of as _season_of

    return _season_of(title, description)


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


class NotModified(Exception):
    pass


async def _get_list(client: httpx.AsyncClient, b: Board, out: BoardResult, url: str, **params: Any) -> Any:
    """A board's list with a conditional request: an unchanged list answers 304 and costs almost nothing."""
    headers = {"If-None-Match": b.etag} if b.etag else None
    r = await client.get(url, params=params or None, headers=headers)
    if r.status_code == 304:
        out.not_modified, out.etag = True, b.etag
        raise NotModified
    r.raise_for_status()
    out.etag = r.headers.get("etag", "")
    return r.json()


# --------------------------------------------------------------------------- Greenhouse
async def greenhouse(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                     ) -> BoardResult:
    base = f"https://boards-api.greenhouse.io/v1/boards/{b.token}"
    out = BoardResult()
    try:
        data = await _get_list(client, b, out, f"{base}/jobs")
    except NotModified:
        return out
    out.postings = len(data.get("jobs", []))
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
    out = BoardResult()
    try:
        try:
            data = await _get_list(client, b, out, f"https://api.lever.co/v0/postings/{b.token}", mode="json")
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404:
                raise
            data = await _get_list(client, b, out, f"https://api.eu.lever.co/v0/postings/{b.token}", mode="json")
    except NotModified:
        return out
    out.postings = len(data)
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
    out = BoardResult()
    try:
        data = await _get_list(client, b, out, f"https://api.ashbyhq.com/posting-api/job-board/{b.token}",
                               includeCompensation="true")
    except NotModified:
        return out
    out.postings = len(data.get("jobs", []))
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
    seen: set[str] = set()
    for query in SEARCH_QUERIES:
        offset = 0
        while True:  # the API filters by keyword; titles are still checked below
            page = await _get(client, base, q=query, limit=100, offset=offset)
            total = page.get("totalFound", 0)
            out.postings = max(out.postings, total)
            content = page.get("content") or []
            for j in content:
                title = (j.get("name") or "").strip()
                ext = str(j.get("id"))
                if ext in seen or not wanted.search(title):
                    continue
                seen.add(ext)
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
            if not content or offset >= total or offset >= 500:
                break
    return out


# --------------------------------------------------------------------------- Eightfold (PCSX career sites)
# Employers on Eightfold's career platform (Microsoft, NVIDIA, Qualcomm, Micron, PayPal and others) publish their
# postings through the same JSON search API their own career page calls. Each site's robots.txt allows /api/pcsx
# and /careers. The API answers 10 postings a page and rate-limits bursts (HTTP 429), so requests to one site are
# spaced out and a 429 is waited out (Retry-After) rather than retried at once.
EIGHTFOLD_PACE_S = 1.5
_ef_last: dict[str, float] = {}
_ef_domain: dict[str, str] = {}


def registrable(host: str) -> str:
    """example.com for jobs.example.com (and example.co.uk for careers.example.co.uk)."""
    parts = (host or "").lower().strip(".").split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in {"co", "com", "ac", "org", "net", "gov", "edu"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


async def _ef_get(client: httpx.AsyncClient, host: str, path: str, params: dict[str, Any] | None = None,
                  pace: float | None = None) -> httpx.Response:
    import asyncio
    import time

    gap = EIGHTFOLD_PACE_S if pace is None else pace
    for attempt in range(4):
        wait = _ef_last.get(host, 0.0) + gap - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        _ef_last[host] = time.monotonic()
        r = await client.get(f"https://{host}{path}", params=params, headers={"Accept": "application/json"})
        if r.status_code != 429:
            r.raise_for_status()
            return r
        try:
            delay = float(r.headers.get("retry-after") or 0)
        except ValueError:
            delay = 0.0
        await asyncio.sleep(min(120.0, delay or 20.0 * (attempt + 1)))
    r.raise_for_status()
    return r


async def _ef_domain_of(client: httpx.AsyncClient, host: str) -> str:
    """The `domain` the site's API expects: named in its careers page, else the site's own registrable domain.
    A candidate is used only once the API accepts it."""
    if host in _ef_domain:
        return _ef_domain[host]
    candidates: list[str] = []
    try:
        page = await _ef_get(client, host, "/careers")
        candidates += re.findall(r"domain=([a-z0-9][a-z0-9.-]+\.[a-z]{2,})", page.text[:400_000])
        candidates.append(registrable(page.url.host or host))
    except httpx.HTTPError:
        pass
    candidates.append(registrable(host))
    # lockheedmartin.eightfold.ai and explore.jobs.netflix.net answer for <name>.com
    name = host.split(".")[0] if host.endswith(".eightfold.ai") else registrable(host).split(".")[0]
    candidates.append(f"{name}.com")
    for dom in dict.fromkeys(c for c in candidates if not c.endswith("eightfold.ai")):
        try:
            data = (await _ef_get(client, host, "/api/pcsx/search", {"domain": dom, "query": "intern", "start": 0})).json()
        except (httpx.HTTPError, ValueError):
            continue
        if isinstance(data.get("data"), dict) and "positions" in data["data"]:
            _ef_domain[host] = dom
            return dom
    raise ValueError(f"{host}: not an Eightfold career site (no search API answered)")


def _ef_location(p: dict) -> str:
    locs = p.get("standardizedLocations") or p.get("locations") or []
    if isinstance(locs, str):
        locs = [locs]
    return "; ".join(str(x) for x in locs if x)


async def eightfold(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                    ) -> BoardResult:
    host = b.token.lower()
    dom = await _ef_domain_of(client, host)
    out = BoardResult(company=b.name)
    seen_ids: set[str] = set()
    for query in SEARCH_QUERIES:
        start = 0
        while True:
            data = (await _ef_get(client, host, "/api/pcsx/search", {"domain": dom, "query": query, "start": start})
                    ).json().get("data") or {}
            page = data.get("positions") or []
            total = int(data.get("count") or 0)
            out.postings = max(out.postings, total)
            for p in page:
                ext = str(p.get("id") or "")
                title = (p.get("name") or "").strip()
                if not ext or ext in seen_ids or not wanted.search(title):
                    continue
                seen_ids.add(ext)
                if ext in known:
                    out.unchanged.append(ext)
                    continue
                try:
                    d = ((await _ef_get(client, host, "/api/pcsx/position_details",
                                        {"position_id": ext, "domain": dom, "hl": "en"})).json().get("data") or {})
                except httpx.HTTPStatusError as e:
                    if e.response.status_code == 404:
                        continue  # taken down between the list and the details
                    raise
                url = d.get("publicUrl") or f"https://{host}{p.get('positionUrl') or f'/careers/job/{ext}'}"
                loc = _ef_location(d) or _ef_location(p)
                desc = html_to_text(d.get("jobDescription") or "")
                stated = d.get("workLocationOption") or p.get("workLocationOption")
                out.jobs.append(Job(
                    source=f"eightfold:{host}", external_id=ext, company=b.name or registrable(host).split(".")[0],
                    title=title, location=loc, remote=workplace_of(stated, loc) == "remote", description=desc, url=url,
                    apply_url=canonical_url(url), posted_at=parse_time(p.get("postedTs") or d.get("postedTs")),
                    ats="eightfold", season=season_of(title, desc), compensation=pay_stated(desc),
                    workplace=workplace_of(stated, loc)))
            start += len(page)
            if not page or start >= total or start >= 1000:
                break
    return out


READERS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "smartrecruiters": smartrecruiters,
           "eightfold": eightfold}

# Board ids in employers' own application links (what the employer directory is grown from).
BOARD_PATTERNS = [
    ("greenhouse", re.compile(r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_app\?for=)?([A-Za-z0-9_-]+)", re.I)),
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"jobs(?:\.eu)?\.lever\.co/([A-Za-z0-9_.-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)", re.I)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)", re.I)),
    # Eightfold career sites: <tenant>.eightfold.ai or the employer's own host, with /careers/job/<numeric id>.
    ("eightfold", re.compile(r"https?://([a-z0-9-]+\.eightfold\.ai)/", re.I)),
    ("eightfold", re.compile(r"https?://([a-z0-9.-]+\.[a-z]{2,})/careers/job/\d{9,}", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/(?:api/v\d/accounts/)?([A-Za-z0-9_-]+)", re.I)),
    ("oracle_hcm", re.compile(r"https?://([a-z0-9-]+\.fa(?:\.[a-z0-9-]+)?\.oraclecloud\.com)/hcmUI/CandidateExperience/"
                              r"[a-z-]+/sites/([A-Za-z0-9_]+)", re.I)),
]
_NOT_BOARDS = {"embed", "jobs", "job", "v1", "oauth", "api", "careers", "search"}


def board_from_url(url: str) -> Board | None:
    """The employer board an application link belongs to, if it is on an ATS with a public API."""
    for ats, rx in BOARD_PATTERNS:
        if m := rx.search(url or ""):
            token = m.group(1) if ats != "oracle_hcm" else f"{m.group(1)}|{m.group(2)}"
            if token.lower() in _NOT_BOARDS:
                continue
            return Board(ats, token)
    return None


# Employer career sites with their own JSON (official.py). Imported last: official.py builds on this module.
from .official import OFFICIAL_READERS  # noqa: E402

READERS.update(OFFICIAL_READERS)

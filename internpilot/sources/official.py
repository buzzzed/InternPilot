"""Readers for employers' own career sites that publish their listings as JSON (or as data embedded in the page),
for employers that don't use one of the shared job-board APIs in ats_api.py.

* amazon       https://www.amazon.jobs/en/search.json (the JSON behind amazon.jobs search; robots.txt allows it)
* apple        https://jobs.apple.com/en-us/search?team=internships-STDNT-INTRN (the page embeds its results as JSON;
               jobs.apple.com publishes no robots.txt restrictions)
* google       https://www.google.com/about/careers/applications/jobs/results/ (results embedded in the page).
               robots.txt disallows the `page=` parameter, so only first pages are read: several focused searches
               (each one page) instead of paging. The reader reports how many of the site's stated total it saw.
* jibe         <host>/api/jobs (career sites built on iCIMS Jibe, e.g. careers.amd.com; crawl-delay honoured)
* oracle_hcm   <host>/hcmRestApi/resources/latest/recruitingCEJobRequisitions (Oracle Recruiting Cloud candidate
               experience sites, e.g. JPMorgan Chase; token "<host>|<siteNumber>")
* workable     https://apply.workable.com/api/v3/accounts/<account>/jobs (Workable's public job-board API)
* janestreet   https://www.janestreet.com/jobs/main.json (the list behind Jane Street's own jobs page)

As in ats_api.py: every stored fact comes from the source, nothing is guessed, and a source that answers with a bot
check is never worked around (that raises, so the board backs off and shows as failing).
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from ..models import Job
from ..security import html_to_text
from .ats_api import Board, BoardResult, pay_stated, workplace_of
from .base import canonical_url, parse_time

_last: dict[str, float] = {}
PACE = {"careers.amd.com": 5.0}       # crawl-delay from robots.txt
DEFAULT_PACE = 1.0


class BotCheck(RuntimeError):
    """The site answered with a challenge page instead of data. Never worked around."""


async def paced(client: httpx.AsyncClient, method: str, url: str, **kw: Any) -> httpx.Response:
    host = httpx.URL(url).host
    gap = PACE.get(host, DEFAULT_PACE)
    for attempt in range(3):
        wait = _last.get(host, 0.0) + gap - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        _last[host] = time.monotonic()
        r = await client.request(method, url, **kw)
        if r.status_code == 429:
            try:
                delay = float(r.headers.get("retry-after") or 0)
            except ValueError:
                delay = 0.0
            await asyncio.sleep(min(120.0, delay or 15.0 * (attempt + 1)))
            continue
        if r.status_code in (403, 503) and "html" in r.headers.get("content-type", ""):
            raise BotCheck(f"{host} answered HTTP {r.status_code} with a page, not data (bot protection?)")
        r.raise_for_status()
        return r
    r.raise_for_status()
    return r


def _date_words(s: str | None) -> datetime | None:
    """'December 11, 2026' / 'Dec 11, 2026' → aware datetime (UTC midnight)."""
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime((s or "").strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _job(b: Board, ext: str, title: str, company: str, **kw: Any) -> Job:
    from ..classify import season_of

    desc = kw.get("description", "")
    kw.setdefault("compensation", pay_stated(desc))
    kw.setdefault("season", season_of(title, desc))
    kw.setdefault("apply_url", canonical_url(kw.get("url", "")))
    return Job(source=f"{b.ats}:{b.token}" if b.token else b.ats, external_id=ext, company=company, title=title, **kw)


# --------------------------------------------------------------------------- Amazon
async def amazon(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                 ) -> BoardResult:
    out = BoardResult(company="Amazon")
    seen: set[str] = set()
    for query in ("intern", "co-op"):
        offset = 0
        while True:
            data = (await paced(client, "GET", "https://www.amazon.jobs/en/search.json", params={
                "base_query": query, "offset": offset, "result_limit": 100, "sort": "recent"})).json()
            page = data.get("jobs") or []
            out.postings = max(out.postings, int(data.get("hits") or 0))
            for j in page:
                ext = str(j.get("id_icims") or j.get("id") or "")
                title = (j.get("title") or "").strip()
                if not ext or ext in seen or not wanted.search(title):
                    continue
                seen.add(ext)
                if ext in known:
                    out.unchanged.append(ext)
                    continue
                desc = "\n\n".join(html_to_text(j.get(k) or "") for k in
                                   ("description", "basic_qualifications", "preferred_qualifications")).strip()
                loc = j.get("normalized_location") or j.get("location") or ""
                url = f"https://www.amazon.jobs{j.get('job_path')}" if j.get("job_path") else ""
                out.jobs.append(_job(b, ext, title, "Amazon", location=loc, description=desc, url=url,
                                     apply_url=canonical_url(url), posted_at=_date_words(j.get("posted_date")),
                                     ats="amazon", workplace=workplace_of(None, loc), remote="remote" in loc.lower()))
            offset += len(page)
            if not page or offset >= min(out.postings, 1000):
                break
    return out


# --------------------------------------------------------------------------- Apple
_APPLE_DATA = re.compile(r'window\.__staticRouterHydrationData\s*=\s*JSON\.parse\("(.*?)"\);', re.S)


def _apple_payload(html: str) -> dict:
    m = _APPLE_DATA.search(html)
    if not m:
        raise ValueError("jobs.apple.com: results data not found in the page")
    return json.loads(json.loads('"' + m.group(1) + '"'))


async def apple(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                ) -> BoardResult:
    out = BoardResult(company="Apple")
    page_no = 1
    seen: set[str] = set()
    while page_no <= 20:
        html = (await paced(client, "GET", "https://jobs.apple.com/en-us/search", params={
            "team": "internships-STDNT-INTRN", "location": "united-states-USA", "sort": "newest",
            "page": page_no})).text
        sr = (_apple_payload(html).get("loaderData") or {}).get("search") or {}
        rows = sr.get("searchResults") or []
        out.postings = int(sr.get("totalRecords") or 0)
        for r in rows:
            ext = str(r.get("id") or r.get("reqId") or "")
            title = (r.get("postingTitle") or "").strip()
            if not ext or ext in seen:
                continue
            seen.add(ext)
            if ext in known:
                out.unchanged.append(ext)
                continue
            locs = r.get("locations") or []
            loc = "; ".join(x for x in (", ".join(y for y in (L.get("name"), L.get("countryName")) if y)
                                        for L in locs) if x)
            slug = r.get("transformedPostingTitle") or ""
            url = f"https://jobs.apple.com/en-us/details/{r.get('positionId')}/{slug}"
            out.jobs.append(_job(b, ext, title, "Apple", location=loc, description=r.get("jobSummary") or "",
                                 url=url, posted_at=parse_time(r.get("postDateInGMT")), ats="apple",
                                 workplace="remote" if r.get("homeOffice") else ""))
        if not rows or len(seen) >= out.postings:
            break
        page_no += 1
    return out


# --------------------------------------------------------------------------- Google
_GOOGLE_DS = re.compile(r"AF_initDataCallback\(\{key: 'ds:1', hash: '\d+', data:(.*?), sideChannel: \{\}\}\);",
                        re.S)
# One page each (robots.txt forbids page=): focused searches whose union covers the internship listings.
GOOGLE_QUERIES = ("", "intern", "software", "hardware", "research", "engineering", "data", "business", "phd",
                  "bachelor", "student researcher", "silicon", "machine learning", "product", "security")


def _google_rows(html: str) -> tuple[list, int]:
    m = _GOOGLE_DS.search(html)
    if not m:
        raise ValueError("google careers: results data not found in the page")
    d = json.loads(m.group(1))
    total = d[2] if len(d) > 2 and isinstance(d[2], int) else 0
    return (d[0] or []), total


def _google_text(cell: Any) -> str:
    return html_to_text(cell[1]) if isinstance(cell, list) and len(cell) > 1 and isinstance(cell[1], str) else ""


async def google(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                 ) -> BoardResult:
    out = BoardResult(company="Google")
    seen: set[str] = set()
    for q in GOOGLE_QUERIES:
        html = (await paced(client, "GET", "https://www.google.com/about/careers/applications/jobs/results/",
                            params={"q": q, "target_level": "INTERN_AND_APPRENTICE", "sort_by": "date"})).text
        rows, total = _google_rows(html)
        if not q:
            out.postings = total
        for e in rows:
            if not isinstance(e, list) or len(e) < 10:
                continue
            ext, title = str(e[0]), (e[1] or "").strip()
            if ext in seen:
                continue
            seen.add(ext)
            if ext in known:
                out.unchanged.append(ext)
                continue
            company = e[7] if len(e) > 7 and isinstance(e[7], str) and e[7] else "Google"
            locs = e[9] or []
            loc = "; ".join(x[0] for x in locs if isinstance(x, list) and x and isinstance(x[0], str))
            desc = "\n\n".join(t for t in (_google_text(e[10]) if len(e) > 10 else "", _google_text(e[3]),
                                           _google_text(e[4]), _google_text(e[19]) if len(e) > 19 else "") if t)
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
            url = f"https://www.google.com/about/careers/applications/jobs/results/{ext}-{slug}"
            ts = e[12][0] if len(e) > 12 and isinstance(e[12], list) and e[12] and isinstance(e[12][0], int) else None
            posted = datetime.fromtimestamp(ts, tz=timezone.utc) if ts else None
            out.jobs.append(_job(b, ext, title, company, location=loc, description=desc, url=url, posted_at=posted,
                                 ats="google"))
    out.partial = len(seen) < out.postings
    return out


# --------------------------------------------------------------------------- Jibe (iCIMS)
async def jibe(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
               ) -> BoardResult:
    host = b.token.lower()
    out = BoardResult(company=b.name)
    seen: set[str] = set()
    for query in ("intern", "co-op", "student"):
        page_no = 1
        while page_no <= 10:
            data = (await paced(client, "GET", f"https://{host}/api/jobs", params={
                "keywords": query, "page": page_no, "limit": 100})).json()
            rows = data.get("jobs") or []
            out.postings = max(out.postings, int(data.get("totalCount") or 0))
            for row in rows:
                j = row.get("data") or row
                ext = str(j.get("req_id") or j.get("slug") or "")
                title = (j.get("title") or "").strip()
                if not ext or ext in seen or not wanted.search(title):
                    continue
                seen.add(ext)
                out.company = out.company or j.get("hiring_organization") or ""
                if ext in known and not (j.get("update_date") and
                                         (parse_time(j["update_date"]) or datetime.min.replace(tzinfo=timezone.utc))
                                         > (known[ext] or datetime.max.replace(tzinfo=timezone.utc))):
                    out.unchanged.append(ext)
                    continue
                desc = "\n\n".join(html_to_text(j.get(k) or "") for k in
                                   ("description", "responsibilities", "qualifications")).strip()
                loc = j.get("full_location") or j.get("location_name") or ""
                url = f"https://{host}/careers-home/jobs/{j.get('slug') or ext}"
                out.jobs.append(_job(b, ext, title, b.name or out.company, location=loc, description=desc, url=url,
                                     apply_url=canonical_url(url), posted_at=parse_time(j.get("posted_date")),
                                     ats="jibe", workplace=workplace_of(j.get("location_type"), loc)))
            if not rows or page_no * 100 >= int(data.get("totalCount") or 0):
                break
            page_no += 1
    return out


# --------------------------------------------------------------------------- Oracle Recruiting Cloud
async def oracle_hcm(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                     ) -> BoardResult:
    host, _, site = b.token.partition("|")
    base = f"https://{host}/hcmRestApi/resources/latest"
    out = BoardResult(company=b.name)
    seen: set[str] = set()
    dry = 0
    for page_no in range(20):  # keyword search is fuzzy: stop after two pages without an internship title
        finder = f"findReqs;siteNumber={site},keyword=intern,limit=25,offset={page_no * 25},sortBy=RELEVANCY"
        data = (await paced(client, "GET", f"{base}/recruitingCEJobRequisitions",
                            params={"onlyData": "true", "expand": "requisitionList", "finder": finder})).json()
        items = data.get("items") or [{}]
        out.postings = int(items[0].get("TotalJobsCount") or 0)
        reqs = items[0].get("requisitionList") or []
        hits = 0
        for r in reqs:
            ext, title = str(r.get("Id") or ""), (r.get("Title") or "").strip()
            if not ext or ext in seen or not wanted.search(title):
                continue
            hits += 1
            seen.add(ext)
            if ext in known:
                out.unchanged.append(ext)
                continue
            dfind = f'ById;Id="{ext}",siteNumber={site}'
            try:
                det = ((await paced(client, "GET", f"{base}/recruitingCEJobRequisitionDetails", params={
                    "expand": "all", "onlyData": "true", "finder": dfind})).json().get("items") or [{}])[0]
            except httpx.HTTPStatusError:
                det = {}
            desc = "\n\n".join(html_to_text(det.get(k) or "") for k in
                               ("ExternalDescriptionStr", "ExternalResponsibilitiesStr",
                                "ExternalQualificationsStr")).strip() or (r.get("ShortDescriptionStr") or "")
            loc = r.get("PrimaryLocation") or ""
            url = f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{ext}"
            out.jobs.append(_job(b, ext, title, b.name or host.split(".")[0], location=loc, description=desc,
                                 url=url, posted_at=parse_time(det.get("ExternalPostedStartDate")) or
                                 _date_words(r.get("PostedDate")),
                                 deadline=parse_time(det.get("ExternalPostedEndDate")), ats="oracle_hcm",
                                 workplace=workplace_of(r.get("WorkplaceType"), loc)))
        dry = 0 if hits else dry + 1
        if not reqs or dry >= 2 or (page_no + 1) * 25 >= out.postings:
            break
    return out


# --------------------------------------------------------------------------- Workable
async def workable(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                   ) -> BoardResult:
    acct = b.token
    out = BoardResult(company=b.name)
    body: dict[str, Any] = {"query": "", "location": [], "department": [], "worktype": [], "remote": []}
    rows: list[dict] = []
    for _ in range(20):
        data = (await paced(client, "POST", f"https://apply.workable.com/api/v3/accounts/{acct}/jobs", json=body)).json()
        rows += data.get("results") or []
        out.postings = int(data.get("total") or len(rows))
        if not data.get("nextPage"):
            break
        body["token"] = data["nextPage"]
    for r in rows:
        ext, title = str(r.get("shortcode") or r.get("id") or ""), (r.get("title") or "").strip()
        if not ext or not wanted.search(title):
            continue
        if ext in known:
            out.unchanged.append(ext)
            continue
        try:
            d = (await paced(client, "GET", f"https://apply.workable.com/api/v2/accounts/{acct}/jobs/{ext}")).json()
        except httpx.HTTPStatusError:
            d = {}
        desc = "\n\n".join(html_to_text(d.get(k) or "") for k in ("description", "requirements", "benefits")).strip()
        L = r.get("location") or {}
        loc = ", ".join(x for x in (L.get("city"), L.get("region"), L.get("country")) if x)
        url = f"https://apply.workable.com/{acct}/j/{ext}/"
        out.jobs.append(_job(b, ext, title, b.name or acct, location=loc, description=desc, url=url,
                             posted_at=parse_time(r.get("published")), ats="workable",
                             workplace=workplace_of(r.get("workplace"), loc), remote=bool(r.get("remote"))))
    return out


# --------------------------------------------------------------------------- Jane Street
async def janestreet(client: httpx.AsyncClient, b: Board, wanted: re.Pattern, known: dict[str, datetime | None]
                     ) -> BoardResult:
    rows = (await paced(client, "GET", "https://www.janestreet.com/jobs/main.json")).json()
    out = BoardResult(company="Jane Street", postings=len(rows))
    for r in rows:
        title = (r.get("position") or "").strip()
        avail = r.get("availability") or ""
        ext = str(r.get("id") or "")
        if not ext or not (wanted.search(title) or re.search(r"intern", avail, re.I)):
            continue
        if ext in known:
            out.unchanged.append(ext)
            continue
        if "intern" not in title.lower() and re.search(r"intern", avail, re.I):
            title = f"{title} ({avail})"
        city = {"NYC": "New York, NY", "CHI": "Chicago, IL", "LDN": "London, UK", "HKG": "Hong Kong",
                "SGP": "Singapore", "AMS": "Amsterdam, Netherlands"}.get(r.get("city") or "", r.get("city") or "")
        pay = (f"USD {r['min_salary']} – {r['max_salary']}" if r.get("min_salary") and r.get("max_salary") else "")
        url = f"https://www.janestreet.com/join-jane-street/position/{quote(ext)}/"
        out.jobs.append(_job(b, ext, title, "Jane Street", location=city, description=html_to_text(r.get("overview") or ""),
                             url=url, ats="janestreet", compensation=pay))
    return out


OFFICIAL_READERS = {"amazon": amazon, "apple": apple, "google": google, "jibe": jibe, "oracle_hcm": oracle_hcm,
                    "workable": workable, "janestreet": janestreet}

"""Where recruiters come from. Only sources that allow this use, and never LinkedIn itself.

LinkedIn's User Agreement forbids bots, scrapers and automated messages or invitations, and its people-search and
messaging APIs are open only to approved partners, so nothing here requests, reads or automates linkedin.com. The
sources are:

* Hunter.io (optional; the user's own key, free plan 50 credits a month): the Domain Search API returns people whose
  work addresses Hunter found on public web pages, with their position and, often, their LinkedIn profile. A free
  Email Count call runs first, so a company with no HR/recruiting contacts on file costs no credits.
* Brave Search API (optional; the user's own key, $5 of free credit a month, then $5 per 1,000 searches): one public
  web search per company for recruiter profiles. Only the search engine's result titles and links are read.
* People the user adds: a LinkedIn profile link they found in their own browser, with the name and title.

Each source returns the same `Found` record. Nobody is invented: a person needs a full name and a title from the
source itself, and a match is dropped when the source tied it to a website that doesn't look like the company's.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from ..logos import domain_matches

HUNTER = "https://api.hunter.io/v2"
BRAVE = "https://api.search.brave.com/res/v1/web/search"
TIMEOUT = 20.0


@dataclass
class Found:
    name: str
    title: str
    source: str
    linkedin_url: str | None = None
    email: str | None = None
    source_url: str | None = None


@dataclass
class SourceResult:
    found: list[Found] = field(default_factory=list)
    note: str = ""          # one line for the user: what happened, in plain words
    credits: int | None = None


class SourceError(RuntimeError):
    """A source that could not be used (bad key, quota spent): shown to the user, never retried in a loop."""


# ------------------------------------------------------------------ LinkedIn links (opened by the user)

PROFILE_RX = re.compile(r"^https?://([a-z]{2,3}\.)?(www\.)?linkedin\.com/in/([A-Za-z0-9\-_%]{2,100})/?", re.I)


def linkedin_profile(url: str | None) -> str | None:
    """A LinkedIn profile link in one canonical form, or None if it is not one."""
    if not url:
        return None
    u = url.strip()
    if not u.lower().startswith("http"):
        u = "https://" + u.lstrip("/") if "linkedin.com/in/" in u.lower() else f"https://www.linkedin.com/in/{u}"
    m = PROFILE_RX.match(u)
    return f"https://www.linkedin.com/in/{m.group(3).lower()}" if m else None


def name_from_profile(url: str) -> str:
    """'https://www.linkedin.com/in/jane-doe-4a1b2c3' -> 'Jane Doe' (a guess the user confirms, never stored as-is)."""
    p = linkedin_profile(url)
    if not p:
        return ""
    words = [w for w in p.rsplit("/", 1)[-1].split("-") if w and not re.search(r"\d", w) and len(w) > 1]
    return " ".join(w.capitalize() for w in words[:3])


def people_search(keywords: str) -> str:
    return "https://www.linkedin.com/search/results/people/?" + urlencode({"keywords": keywords})


def search_links(company: str, families: set[str]) -> list[dict[str, str]]:
    """People searches for the user to open in their own browser (LinkedIn needs them signed in, as themselves)."""
    links = [{"label": "University recruiters", "url": people_search(f"university recruiter {company}")}]
    if "hardware" in families:
        links.append({"label": "Hardware recruiters", "url": people_search(f"hardware recruiter {company}")})
    links.append({"label": "Technical recruiters", "url": people_search(f"technical recruiter {company}")})
    return links


def mailto(email: str, subject: str, body: str) -> str:
    return f"mailto:{email}?subject={quote(subject)}&body={quote(body)}"


# ------------------------------------------------------------------ Hunter.io

def _hunter_error(r: httpx.Response) -> SourceError:
    try:
        detail = r.json()["errors"][0].get("details", "")
    except Exception:  # noqa: BLE001
        detail = r.text[:200]
    if r.status_code == 401:
        return SourceError("Hunter rejected the API key")
    if r.status_code == 429:
        return SourceError("Hunter's monthly credits are used up")
    if r.status_code == 403:
        return SourceError("Hunter is rate limiting requests; try again in a minute")
    return SourceError(f"Hunter error {r.status_code}: {detail}")


def hunter(company: str, key: str, client: httpx.Client | None = None) -> SourceResult:
    """Recruiting contacts Hunter has on file for the company."""
    own = client is None
    cl = client or httpx.Client(timeout=TIMEOUT)
    try:
        r = cl.get(f"{HUNTER}/email-count", params={"company": company, "type": "personal", "api_key": key})
        if r.status_code != 200:
            raise _hunter_error(r)
        hr = int((r.json().get("data") or {}).get("department", {}).get("hr") or 0)
        if hr == 0:
            return SourceResult(note="Hunter has no recruiting contacts on file for this company (no credits used)",
                                credits=0)
        r = cl.get(f"{HUNTER}/domain-search", params={"company": company, "department": "hr", "type": "personal",
                                                      "limit": 10, "api_key": key})
        if r.status_code != 200:
            raise _hunter_error(r)
        credits = int(r.headers.get("X-Credits-Used", "0") or 0) if r.headers.get("X-Credits-Used") else None
        return parse_hunter(company, r.json(), credits)
    except httpx.HTTPError as e:
        raise SourceError(f"Couldn't reach Hunter ({type(e).__name__})") from e
    finally:
        if own:
            cl.close()


def parse_hunter(company: str, payload: dict[str, Any], credits: int | None = None) -> SourceResult:
    data = payload.get("data") or {}
    domain = data.get("domain") or ""
    if domain and not domain_matches(domain, company) and not _org_matches(data.get("organization"), company):
        return SourceResult(note=f"Hunter matched this company to {domain}, which doesn't look like its website; "
                                 "skipped", credits=credits)
    out: list[Found] = []
    for e in data.get("emails") or []:
        first, last = (e.get("first_name") or "").strip(), (e.get("last_name") or "").strip()
        title = (e.get("position") or e.get("position_raw") or "").strip()
        if not first or not last or not title:
            continue
        li = e.get("linkedin")
        srcs = e.get("sources") or []
        out.append(Found(name=f"{first} {last}", title=title, source="hunter", email=e.get("value"),
                         linkedin_url=linkedin_profile(li) if li else None,
                         source_url=srcs[0].get("uri") if srcs and isinstance(srcs[0], dict) else None))
    note = f"Hunter found {len(out)} recruiting contact(s)" + (f" at {domain}" if domain else "")
    return SourceResult(found=out, note=note, credits=credits)


def _org_matches(org: str | None, company: str) -> bool:
    if not org:
        return False
    a = re.sub(r"[^a-z0-9]", "", org.lower())
    b = re.sub(r"[^a-z0-9]", "", company.lower())
    return bool(a and b and (a.startswith(b) or b.startswith(a)))


# ------------------------------------------------------------------ Brave Search

TITLE_SPLIT = re.compile(r"\s+[-–—|]\s+|\s+at\s+", re.I)


def brave_query(company: str, families: set[str]) -> str:
    kinds = '"university" OR "campus" OR "early career" OR "technical"'
    if "hardware" in families:
        kinds += ' OR "hardware"'
    return f'site:linkedin.com/in "{company}" recruiter ({kinds})'


def brave(company: str, key: str, families: set[str], client: httpx.Client | None = None) -> SourceResult:
    own = client is None
    cl = client or httpx.Client(timeout=TIMEOUT)
    try:
        r = cl.get(BRAVE, params={"q": brave_query(company, families), "count": 20},
                   headers={"X-Subscription-Token": key, "Accept": "application/json"})
        if r.status_code in (401, 403):
            raise SourceError("Brave Search rejected the API key")
        if r.status_code == 429:
            raise SourceError("Brave Search credit or rate limit reached")
        if r.status_code != 200:
            raise SourceError(f"Brave Search error {r.status_code}")
        return parse_brave(company, r.json())
    except httpx.HTTPError as e:
        raise SourceError(f"Couldn't reach Brave Search ({type(e).__name__})") from e
    finally:
        if own:
            cl.close()


def brave_results(query: str, key: str, client: httpx.Client | None = None) -> list[dict[str, str]]:
    """Raw web results for one query (url, title, description), for research on providers without web search."""
    own = client is None
    cl = client or httpx.Client(timeout=TIMEOUT)
    try:
        r = cl.get(BRAVE, params={"q": query, "count": 20},
                   headers={"X-Subscription-Token": key, "Accept": "application/json"})
        if r.status_code in (401, 403):
            raise SourceError("Brave Search rejected the API key")
        if r.status_code == 429:
            raise SourceError("Brave Search credit or rate limit reached")
        if r.status_code != 200:
            raise SourceError(f"Brave Search error {r.status_code}")
        return [{"url": str(x.get("url") or ""), "title": str(x.get("title") or ""),
                 "description": str(x.get("description") or "")}
                for x in (r.json().get("web") or {}).get("results") or []]
    except httpx.HTTPError as e:
        raise SourceError(f"Couldn't reach Brave Search ({type(e).__name__})") from e
    finally:
        if own:
            cl.close()


def _company_in(text: str, company: str) -> bool:
    toks = [t for t in re.findall(r"[a-z0-9&]+", company.lower()) if t not in {"inc", "llc", "corp", "the", "co"}]
    low = text.lower()
    return bool(toks) and all(re.search(rf"\b{re.escape(t)}\b", low) for t in toks[:2])


def parse_brave(company: str, payload: dict[str, Any]) -> SourceResult:
    """Result titles look like 'Jane Doe - University Recruiter - Acme | LinkedIn'. Anything else is skipped."""
    from .rank import RECRUITING, STUDENT_PROGRAMS

    out: list[Found] = []
    for res in (payload.get("web") or {}).get("results") or []:
        url = linkedin_profile(res.get("url"))
        title = re.sub(r"\s*\|\s*LinkedIn\s*$", "", res.get("title") or "", flags=re.I).strip()
        if not url or not title:
            continue
        parts = [p.strip() for p in TITLE_SPLIT.split(title) if p.strip()]
        if len(parts) < 2:
            continue
        name, role = parts[0], " - ".join(parts[1:])
        if not re.fullmatch(r"[A-Z][\w'’.\-]+(\s+[A-Z][\w'’.\-]+){1,3}", name):
            continue
        if not _company_in(title + " " + (res.get("description") or ""), company):
            continue
        if not (RECRUITING.search(role) or STUDENT_PROGRAMS.search(role)):
            continue
        role = re.sub(rf"\s*-\s*{re.escape(company)}.*$", "", role, flags=re.I) or role
        out.append(Found(name=name, title=role, source="brave", linkedin_url=url, source_url=res.get("url")))
    return SourceResult(found=out, note=f"Public search found {len(out)} recruiter profile(s)")


__all__ = ["Found", "SourceError", "SourceResult", "brave", "hunter", "linkedin_profile", "mailto",
           "name_from_profile", "parse_brave", "parse_hunter", "people_search", "search_links"]

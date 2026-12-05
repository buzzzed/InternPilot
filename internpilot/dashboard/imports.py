"""Add one posting to InternPilot from its employer's job-board link (the Chrome side panel's "Add to InternPilot").

The link is only parsed for the board name and posting id. The posting itself is read from the same official public
board APIs discovery already uses (Greenhouse, Lever, Ashby), never from the page the person has open and never from
any job site's private pages, so a site the person is signed in to (Runway, LinkedIn, ...) is not read or scraped.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

import httpx

from ..models import Job
from ..sources.public_boards import UA, AshbySource, GreenhouseSource, LeverSource, _HTTPSource


class ImportError_(ValueError):
    """A link that cannot be imported, with a message for the person."""


def parse_posting(url: str) -> tuple[str, str, str]:
    """(ats, board token, posting id) for a supported employer posting link."""
    p = urlparse(url.strip())
    if p.scheme not in {"http", "https"} or not p.hostname:
        raise ImportError_("not a web link")
    host = p.hostname.lower()
    parts = [x for x in p.path.split("/") if x]
    qs = parse_qs(p.query)
    if host.endswith("greenhouse.io"):
        if len(parts) >= 3 and parts[1] == "jobs" and parts[2].isdigit():
            return "greenhouse", parts[0], parts[2]
        if qs.get("for") and qs.get("token", qs.get("gh_jid")):
            return "greenhouse", qs["for"][0], (qs.get("token") or qs["gh_jid"])[0]
    elif re.fullmatch(r"jobs(\.eu)?\.lever\.co", host) and len(parts) >= 2:
        return "lever", parts[0], parts[1]
    elif host == "jobs.ashbyhq.com" and len(parts) >= 2:
        return "ashby", parts[0], parts[1]
    elif "myworkdayjobs.com" in host or "myworkdaysite.com" in host:
        raise ImportError_("Workday postings need a candidate account and have no public posting API, so they "
                           "can't be added from the side panel yet")
    raise ImportError_("this page is not a Greenhouse, Lever or Ashby job posting")


def as_import(job: Job) -> Job:
    """The posting under its own source scope, so a configured board whose title filter skips it never marks it
    closed. (Same posting found by discovery too: the duplicate check links them.)"""
    d = job.model_dump(exclude={"id", "source", "flags"})
    return Job(**d, source=f"import:{job.ats}", flags=sorted(set(job.flags) | {"imported"}))


def fetch_posting(url: str, client: httpx.Client | None = None) -> Job:
    ats, token, pid = parse_posting(url)
    if not re.fullmatch(r"[\w.-]{1,100}", token) or not re.fullmatch(r"[\w-]{1,100}", pid):
        raise ImportError_("unexpected link format")
    client = client or httpx.Client(timeout=20.0, headers=UA, follow_redirects=True)
    src: _HTTPSource
    if ats == "greenhouse":
        src = GreenhouseSource(token, ".", client=client)
    elif ats == "lever":
        src = LeverSource(token, ".", client=client)
    else:
        src = AshbySource(token, ".", client=client)
    try:
        jobs = src.fetch()
    except httpx.HTTPStatusError as e:
        raise ImportError_(f"the {ats} board '{token}' was not found ({e.response.status_code})") from e
    except httpx.HTTPError as e:
        raise ImportError_(f"could not reach {ats}: {type(e).__name__}") from e
    for j in jobs:
        if j.external_id == pid:
            return j
    raise ImportError_("that posting is no longer listed on the employer's board")

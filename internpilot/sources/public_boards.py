"""Official public job-board APIs (no auth, published for exactly this use).

* Greenhouse Job Board API: https://developers.greenhouse.io/job-board.html
* Lever Postings API:       https://github.com/lever/postings-api
* Ashby Job Posting API:    https://developers.ashbyhq.com/docs/public-job-posting-api
"""
from __future__ import annotations

import re

import httpx

from ..models import Job
from ..security import html_to_text
from . import policy
from .base import JobSource, canonical_url, detect_ats, parse_time

UA = {"User-Agent": "InternPilot/0.1 (personal job search tool)"}


class _HTTPSource(JobSource):
    def __init__(self, token: str, title_regex: str, timeout: float = 20.0, client: httpx.Client | None = None):
        self.token = token
        self.title_rx = re.compile(title_regex, re.I)
        self.client = client or httpx.Client(timeout=timeout, headers=UA, follow_redirects=True,
                                                event_hooks=policy.SYNC_HOOKS)

    def scope(self) -> str:
        return f"{self.name}:{self.token}"

    def _wanted(self, title: str) -> bool:
        return bool(self.title_rx.search(title or ""))


class GreenhouseSource(_HTTPSource):
    name = "greenhouse"

    def fetch(self) -> list[Job]:
        r = self.client.get(f"https://boards-api.greenhouse.io/v1/boards/{self.token}/jobs", params={"content": "true"})
        r.raise_for_status()
        data = r.json()
        company = self.token
        jobs = []
        for j in data.get("jobs", []):
            if not self._wanted(j.get("title", "")):
                continue
            company = j.get("company_name") or company
            url = j.get("absolute_url", "")
            loc = (j.get("location") or {}).get("name", "")
            jobs.append(Job(
                source=self.scope(), external_id=str(j.get("id")), company=company, title=j["title"].strip(),
                location=loc, remote="remote" in loc.lower(), description=html_to_text(j.get("content", "")),
                url=url, apply_url=canonical_url(url), posted_at=parse_time(j.get("first_published") or j.get("updated_at")),
                ats=detect_ats(url),
            ))
        return jobs


class LeverSource(_HTTPSource):
    name = "lever"

    def fetch(self) -> list[Job]:
        r = self.client.get(f"https://api.lever.co/v0/postings/{self.token}", params={"mode": "json"})
        if r.status_code == 404:  # some companies live on the EU instance
            r = self.client.get(f"https://api.eu.lever.co/v0/postings/{self.token}", params={"mode": "json"})
        r.raise_for_status()
        jobs = []
        for j in r.json():
            if not self._wanted(j.get("text", "")):
                continue
            cats = j.get("categories") or {}
            desc = j.get("descriptionPlain") or html_to_text(j.get("description", ""))
            for lst in j.get("lists", []) or []:
                desc += f"\n{lst.get('text', '')}\n" + html_to_text(lst.get("content", ""))
            desc += "\n" + (j.get("additionalPlain") or "")
            url = j.get("hostedUrl", "")
            loc = cats.get("location", "") or ", ".join(cats.get("allLocations", []) or [])
            jobs.append(Job(
                source=self.scope(), external_id=j.get("id", ""), company=self.token, title=j["text"].strip(),
                location=loc, remote=(j.get("workplaceType") == "remote") or "remote" in loc.lower(),
                description=desc.strip(), url=url, apply_url=canonical_url(j.get("applyUrl") or url),
                posted_at=parse_time(j.get("createdAt")), ats="lever",
            ))
        return jobs


class AshbySource(_HTTPSource):
    name = "ashby"

    def fetch(self) -> list[Job]:
        r = self.client.get(f"https://api.ashbyhq.com/posting-api/job-board/{self.token}",
                            params={"includeCompensation": "false"})
        r.raise_for_status()
        jobs = []
        for j in r.json().get("jobs", []):
            if not j.get("isListed", True) or not self._wanted(j.get("title", "")):
                continue
            url = j.get("jobUrl", "")
            loc = j.get("location", "") or ""
            jobs.append(Job(
                source=self.scope(), external_id=j.get("id", ""), company=self.token, title=j["title"].strip(),
                location=loc, remote=bool(j.get("isRemote")), description=j.get("descriptionPlain") or
                html_to_text(j.get("descriptionHtml", "")), url=url, apply_url=canonical_url(j.get("applyUrl") or url),
                posted_at=parse_time(j.get("publishedAt")), ats="ashby",
            ))
        return jobs

"""JSON import, simulated-portal fixture feed, and the opt-in Runway reader."""
from __future__ import annotations

import json
import re
from pathlib import Path

import httpx

from ..models import Job
from .base import JobSource, canonical_url, detect_ats, parse_time


def _job_from_dict(d: dict, source: str) -> Job | None:
    if not d.get("title") or not d.get("company"):
        return None
    url = d.get("apply_url") or d.get("url") or ""
    return Job(
        source=source, external_id=str(d.get("id") or d.get("external_id") or url),
        company=" ".join(str(d["company"]).split()), title=" ".join(str(d["title"]).split()),
        location=" ".join(str(d.get("location") or "").split()), remote=bool(d.get("remote")),
        description=d.get("description") or "", url=d.get("url") or url, apply_url=canonical_url(url) if
        detect_ats(url) not in {"sim", "custom", "unknown"} else url,
        posted_at=parse_time(d.get("posted_at")), ats=detect_ats(url),
    )


class JSONImportSource(JobSource):
    """Import postings from a JSON list (e.g. exported from another tool)."""

    name = "import"

    def __init__(self, path: str):
        self.path = path

    def scope(self) -> str:
        return f"import:{Path(self.path).name}"

    def fetch(self) -> list[Job]:
        data = json.loads(Path(self.path).read_text())
        return [j for d in data if (j := _job_from_dict(d, self.scope()))]


class FixtureSource(JobSource):
    """Reads the simulated employer portal's job feed (demo + tests)."""

    name = "fixture"

    def __init__(self, url: str):
        self.url = url

    def fetch(self) -> list[Job]:
        r = httpx.get(self.url, timeout=10)
        r.raise_for_status()
        return [j for d in r.json() if (j := _job_from_dict(d, self.name))]


class RunwaySource(JobSource):
    """Reads Runway's personalised "For You" list from your own logged-in session.

    Runway publishes no API. This reader uses the persistent browser session that
    you sign in to yourself (`python main.py --login https://app.joinrunway.io`),
    reads only what your account can see, resolves each role's employer
    application link, and stops at `max_rows`. Disabled by default; check
    Runway's Terms of Service before enabling.
    """

    name = "runway"

    def __init__(self, browser_factory, start_url: str, max_rows: int = 300, min_match: int = 85):
        self.browser_factory = browser_factory
        self.start_url = start_url
        self.max_rows = max_rows
        self.min_match = min_match

    def fetch(self) -> list[Job]:
        with self.browser_factory() as ctx:
            page = ctx.new_page()
            page.goto(self.start_url, wait_until="domcontentloaded")
            page.wait_for_timeout(4000)
            if "/auth/signin" in page.url or "/signup" in page.url:
                raise PermissionError("Runway session expired: run `python main.py --login https://app.joinrunway.io`")
            rows = page.evaluate(RUNWAY_EXTRACT_JS, {"maxRows": self.max_rows, "minMatch": self.min_match})
            page.close()
        jobs = []
        for r in rows:
            j = _job_from_dict(r, self.name)
            if j:
                j.flags.append(f"runway_match:{r.get('match')}")
                jobs.append(j)
        return jobs


# Runs inside the Runway page. Rows are clickable <tr>s; the Apply button calls
# window.open(employerUrl), which we intercept instead of opening a tab.
RUNWAY_EXTRACT_JS = r"""
async ({maxRows, minMatch}) => {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  for (let i = 0; i < 15; i++) {
    const more = [...document.querySelectorAll('button')].find(b => /Load More Roles/i.test(b.textContent));
    if (!more || document.querySelectorAll('main tbody tr').length >= maxRows) break;
    more.click(); await sleep(2500);
  }
  let last = null;
  window.open = (u) => { last = String(u); return null; };
  const out = [];
  const rows = [...document.querySelectorAll('main tbody tr')].slice(0, maxRows);
  for (const r of rows) {
    const ps = [...r.querySelectorAll('p')].map(p => p.innerText.trim());
    const m = (r.innerText.match(/(\d{1,3})%/) || [])[1];
    const match = m ? parseInt(m) : null;
    if (match !== null && match < minMatch) continue;
    last = null;
    r.querySelector('p')?.click(); await sleep(1500);
    const notYet = () => [...document.querySelectorAll('button')].find(b => /^Not yet$/.test(b.textContent.trim()));
    notYet()?.click();
    const apply = [...document.querySelectorAll('button')].find(b => /Apply to Job/i.test(b.textContent));
    if (apply) { apply.click(); await sleep(1200); }
    notYet()?.click();
    const detail = document.querySelector('[role=dialog], aside, [data-state=open]');
    out.push({title: ps[0], company: (ps[1]||'').replace(/\n/g,' '), location: ps[2], apply_url: last,
              match, description: detail ? detail.innerText.slice(0, 8000) : ''});
  }
  return out;
}
"""

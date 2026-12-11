"""The community internship list (github.com/vanshb03/Summer2027-Internships, MIT licence) as a discovery input.

Two uses, both from its public listings.json:

1. Grow the employer directory. Each listing links (through a short link) to the employer's own application page;
   when that page is on a job board with a public API, the board is added to the directory and from then on read
   directly from the employer (full description, the employer's own dates and links).
2. Postings on systems without a public API (Workday, iCIMS, employer-hosted pages) are kept as postings in their
   own right, with the employer's direct link the list points to, the list's posting date, and no description
   (the source has none; the application agent reads the page itself).

Short links are resolved once (a request that is not followed) and remembered in data/community_links.json.
A listing the list marks inactive, or that disappears from it, closes only after a successful read of the list.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx

from ..models import Job
from .ats_api import Board, board_from_url
from .base import canonical_url, detect_ats

log = logging.getLogger(__name__)

FEED = "https://raw.githubusercontent.com/vanshb03/Summer2027-Internships/dev/.github/scripts/listings.json"
SOURCE = "community:vanshb03"
NAME = "Community list (vanshb03/Summer2027-Internships, MIT)"


@dataclass
class CommunityResult:
    jobs: list[Job] = field(default_factory=list)       # postings on systems without a public API
    boards: list[Board] = field(default_factory=list)   # employer boards to add to the directory
    open_ids: set[str] = field(default_factory=set)     # every active listing id handled this read
    # Job ids of earlier community postings whose listing is still active but is now read from the employer's own
    # board: they stay open (the board read keeps them current) instead of closing for being "missing".
    linked_ids: set[str] = field(default_factory=set)
    listings: int = 0
    unresolved: int = 0
    not_modified: bool = False


class CommunityList:
    def __init__(self, data_dir: Path, feed: str = FEED):
        self.feed = feed
        self.cache_path = Path(data_dir) / "community_links.json"
        self._cache: dict | None = None

    def _load(self) -> dict:
        if self._cache is None:
            try:
                self._cache = json.loads(self.cache_path.read_text())
            except (OSError, ValueError):
                self._cache = {"links": {}, "etag": ""}
        return self._cache

    def _save(self) -> None:
        tmp = self.cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._load()))
        tmp.replace(self.cache_path)

    async def _resolve(self, client: httpx.AsyncClient, urls: list[str], concurrency: int = 6) -> None:
        links = self._load()["links"]
        sem = asyncio.Semaphore(concurrency)

        async def one(u: str) -> None:
            async with sem:
                try:
                    r = await client.get(u, follow_redirects=False)
                    loc = r.headers.get("location", "")
                    if r.status_code in (301, 302, 303, 307, 308) and loc.startswith("http"):
                        links[u] = loc
                    elif r.status_code == 404:
                        links[u] = ""
                except httpx.HTTPError:
                    pass  # tried again next read

        await asyncio.gather(*(one(u) for u in urls))

    async def read(self, client: httpx.AsyncClient, max_resolve: int = 4000) -> CommunityResult:
        cache = self._load()
        headers = {"If-None-Match": cache["etag"]} if cache.get("etag") else {}
        r = await client.get(self.feed, headers=headers)
        out = CommunityResult()
        if r.status_code == 304:
            out.not_modified = True
            return out
        r.raise_for_status()
        data = r.json()
        active = [x for x in data if x.get("active") and x.get("is_visible", True) and x.get("url")]
        out.listings = len(active)
        links = cache["links"]
        todo = [x["url"] for x in active if x["url"] not in links][:max_resolve]
        if todo:
            await self._resolve(client, todo)
        seen_boards: set[tuple[str, str]] = set()
        for x in active:
            target = links.get(x["url"])
            if target is None:
                out.unresolved += 1
                continue
            if not target:
                continue  # the short link is gone
            lid = str(x.get("id"))
            out.open_ids.add(lid)
            board = board_from_url(target)
            if board:
                board.name = (x.get("company_name") or "").strip()
                out.linked_ids.add(Job(source=SOURCE, external_id=lid, company="-", title="-").id)
                if (board.ats, board.token.lower()) not in seen_boards:
                    seen_boards.add((board.ats, board.token.lower()))
                    out.boards.append(board)
                continue  # read directly from the employer's board instead
            season = x.get("season") or ""
            posted = x.get("date_posted")
            out.jobs.append(Job(
                source=SOURCE, external_id=lid, company=(x.get("company_name") or "").strip(),
                title=(x.get("title") or "").strip(), location="; ".join(x.get("locations") or []),
                remote=any("remote" in (loc or "").lower() for loc in x.get("locations") or []),
                description="", url=target, apply_url=canonical_url(target), ats=detect_ats(target),
                posted_at=datetime.fromtimestamp(posted, tz=timezone.utc) if posted else None,
                # The list is the Summer 2027 list; its own season field says which term each listing is for.
                season=f"{season} 2027" if season == "Summer" else season,
                workplace="remote" if any("remote" in (loc or "").lower() for loc in x.get("locations") or []) else ""))
        cache["etag"] = r.headers.get("etag", "")
        if out.unresolved:
            cache["etag"] = ""  # read again next time to finish resolving
        self._save()
        return out

"""Find a company's public job board from what you type: a link to a posting or board, or the company's name.

A link names the board directly (job-boards.greenhouse.io/<board>/…, jobs.lever.co/<board>/…, jobs.ashbyhq.com/<board>,
jobs.smartrecruiters.com/<board>/…). A name is tried as a board id on each job system with a public API (a few spellings:
"Acme Robotics" -> acmerobotics, acme-robotics, acme_robotics); the first board that answers is used. A board is
only added after it answers, so nothing unverified enters the directory.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

import httpx

from . import policy
from .ats_api import API_ATS, READERS, UA, Board, BoardResult, board_from_url


class NotFound(Exception):
    pass


@dataclass
class Found:
    board: Board
    result: BoardResult


def slugs(name: str) -> list[str]:
    n = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|company|technologies|technology)\b\.?", "", name.lower())
    words = re.findall(r"[a-z0-9]+", n)
    if not words:
        return []
    out = ["".join(words), "-".join(words), "_".join(words)]
    if len(words) > 1:
        out.append(words[0])
    seen: list[str] = []
    for s in out:
        if s and s not in seen:
            seen.append(s)
    return seen


async def _try(client: httpx.AsyncClient, board: Board, wanted: re.Pattern) -> BoardResult | None:
    try:
        res = await READERS[board.ats](client, board, wanted, {})
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None
    return res if res.postings or board.ats != "smartrecruiters" else None


async def _find(query: str, wanted: re.Pattern) -> Found:
    q = query.strip()
    async with httpx.AsyncClient(timeout=20, headers=UA, follow_redirects=True,
                                 event_hooks=policy.ASYNC_HOOKS) as client:
        if re.match(r"https?://", q):
            board = board_from_url(q)
            if board is None:
                try:  # a short link or an employer page that redirects to its board
                    r = await client.get(q)
                    board = board_from_url(str(r.url)) or board_from_url(r.text[:200_000])
                except httpx.HTTPError:
                    board = None
            if board is None:
                raise NotFound("That link isn't on a job board with a public listing API (Greenhouse, Lever, Ashby or "
                               "SmartRecruiters). Add the posting itself with Add on the Explore page instead.")
            res = await _try(client, board, wanted)
            if res is None:
                raise NotFound(f"The {board.ats.capitalize()} board '{board.token}' didn't answer. Check the link.")
            board.name = res.company or board.token
            return Found(board, res)
        for slug in slugs(q):
            for ats in API_ATS:
                board = Board(ats, slug, q)
                res = await _try(client, board, wanted)
                if res is not None and res.postings:
                    board.name = res.company or q
                    return Found(board, res)
    raise NotFound(f"Couldn't find a public job board for “{q}”. Paste a link to one of its job postings instead.")


def find_board(query: str, wanted: re.Pattern) -> Found:
    return asyncio.run(_find(query, wanted))

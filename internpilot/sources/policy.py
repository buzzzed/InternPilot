"""Hosts InternPilot never contacts, enforced on every HTTP client that reads job sources.

Workday career sites run bot protection and their terms forbid automated access (CLAUDE.md "Never"). A careers
page can redirect there on its own (corporate.visa.com -> visa.wd5.myworkdayjobs.com), so the rule is checked on
each request a client sends, redirects included, not only on the first URL.
"""
from __future__ import annotations

import re

import httpx

BLOCKED_HOST = re.compile(r"(^|\.)(myworkdayjobs\.com|myworkday\.com|workday\.com|wd\d+\.myworkdaysite\.com)$", re.I)


class BlockedHost(httpx.HTTPError):
    """A request (or a redirect) to a host whose terms or protections rule out automated access."""

    def __init__(self, host: str):
        super().__init__(f"not contacted: {host} (Workday sites are never queried)")


def check(request: httpx.Request) -> None:
    host = request.url.host or ""
    if BLOCKED_HOST.search(host):
        raise BlockedHost(host)


async def acheck(request: httpx.Request) -> None:
    check(request)


SYNC_HOOKS = {"request": [check]}
ASYNC_HOOKS = {"request": [acheck]}

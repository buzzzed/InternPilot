"""Job source interface and ATS detection."""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from urllib.parse import urlparse

from ..models import Job


class JobSource(ABC):
    name: str = "base"

    @abstractmethod
    def fetch(self) -> list[Job]:
        """Return current postings. Raise on transport errors (caller retries)."""

    def scope(self) -> str:
        """Identifier for expiry tracking: postings missing from a successful
        fetch of the same scope are treated as closed."""
        return self.name


ATS_PATTERNS = [
    ("greenhouse", r"(job-boards|boards)\.greenhouse\.io|[?&]gh_jid="),
    ("lever", r"jobs(\.eu)?\.lever\.co"),
    ("ashby", r"jobs\.ashbyhq\.com"),
    ("workday", r"myworkdayjobs\.com|myworkdaysite\.com"),
    ("smartrecruiters", r"smartrecruiters\.com"),
    ("workable", r"(apply|jobs)\.workable\.com"),
    ("icims", r"\.icims\.com"),
    ("oracle", r"oraclecloud\.com"),
    ("successfactors", r"successfactors|jobs\.sap\.com"),
    ("taleo", r"taleo\.net"),
    ("rippling", r"ats\.rippling\.com"),
    ("breezy", r"\.breezy\.hr"),
    ("jazzhr", r"applytojob\.com"),
    ("paylocity", r"paylocity\.com"),
    ("eightfold", r"eightfold\.ai"),
    ("adp", r"adp\.com"),
    ("amazon", r"amazon\.jobs"),
    ("sim", r"127\.0\.0\.1|localhost"),
]

# Portals that require a candidate account before applying.
ACCOUNT_REQUIRED = {"workday", "icims", "oracle", "successfactors", "taleo", "eightfold", "adp", "amazon"}


def detect_ats(url: str) -> str:
    for name, pat in ATS_PATTERNS:
        if re.search(pat, url or "", re.I):
            return name
    return "custom" if url else "unknown"


def canonical_url(url: str) -> str:
    """Strip tracking params so the same posting from two sources matches."""
    if not url:
        return ""
    u = urlparse(url)
    keep = ""
    m = re.search(r"(?:^|&)(gh_jid=\d+)", u.query)
    if m:
        keep = "?" + m.group(1)
    path = u.path.rstrip("/")
    for suffix in ("/apply", "/application"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
    return f"{u.scheme}://{u.netloc.lower()}{path}{keep}"


def parse_time(v) -> datetime | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, tz=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None

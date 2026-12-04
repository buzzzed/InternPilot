"""Job Discovery Agent: pulls every configured source, dedupes, tracks expiry."""
from __future__ import annotations

import logging
from datetime import timedelta

from ..config import Settings
from ..db import Database
from ..models import ACTIVE_TERMINAL, Job, JobStatus, utcnow
from ..security import sanitize_untrusted
from ..sources.base import JobSource
from ..sources.other import FixtureSource, JSONImportSource
from ..sources.public_boards import AshbySource, GreenhouseSource, LeverSource
from .recovery import CircuitBreaker, with_retries

log = logging.getLogger(__name__)


def build_sources(s: Settings, browser_factory=None) -> list[JobSource]:
    d = s.discovery
    out: list[JobSource] = []
    out += [GreenhouseSource(t, d.title_must_match, d.request_timeout_s) for t in d.greenhouse_boards]
    out += [LeverSource(t, d.title_must_match, d.request_timeout_s) for t in d.lever_companies]
    out += [AshbySource(t, d.title_must_match, d.request_timeout_s) for t in d.ashby_orgs]
    out += [JSONImportSource(p) for p in d.import_files]
    if d.fixture_url:
        out.append(FixtureSource(d.fixture_url))
    if d.runway.enabled and browser_factory is not None:
        from ..sources.other import RunwaySource

        out.append(RunwaySource(browser_factory, d.runway.start_url, d.runway.max_rows, d.runway.min_match_pct))
    return out


class DiscoveryAgent:
    def __init__(self, settings: Settings, db: Database, sources: list[JobSource]):
        self.s = settings
        self.db = db
        self.sources = sources
        self.breaker = CircuitBreaker(threshold=3, cooldown_s=6 * 3600)

    def run(self) -> dict:
        stats = {"sources": 0, "fetched": 0, "new": 0, "duplicates": 0, "expired": 0, "errors": 0}
        for src in self.sources:
            scope = src.scope()
            if not self.breaker.allow(scope):
                continue
            try:
                jobs = with_retries(src.fetch, attempts=3,
                                    on_retry=lambda i, e, d, scope=scope: self.db.log(  # type: ignore[misc]
                                        f"{scope}: retry {i} in {d:.0f}s ({e})", "discovery", "warn"))
                self.breaker.success(scope)
            except Exception as e:  # noqa: BLE001 - one bad source never stops the run
                self.breaker.failure(scope)
                stats["errors"] += 1
                self.db.log(f"{scope}: fetch failed: {e}", "discovery", "error")
                continue
            stats["sources"] += 1
            stats["fetched"] += len(jobs)
            seen = set()
            for job in jobs:
                seen.add(job.id)
                r = self.ingest(job)
                stats[r] = stats.get(r, 0) + 1
            stats["expired"] += self._expire_missing(scope, seen)
        self.db.log(
            f"Discovery: {stats['fetched']} postings from {stats['sources']} sources, "
            f"{stats['new']} new, {stats['duplicates']} duplicates, {stats['expired']} expired",
            "discovery", data=stats)
        return stats

    def ingest(self, job: Job) -> str:
        """Insert or refresh a posting. Returns 'new' | 'updated' | 'duplicates'."""
        job.description, flags = sanitize_untrusted(job.description)
        job.flags = sorted(set(job.flags + flags))
        existing = self.db.get_job(job.id)
        if existing:
            existing.last_seen_at = utcnow()
            if job.description and len(job.description) > len(existing.description):
                existing.description = job.description
            if existing.status == JobStatus.EXPIRED:
                existing.status = JobStatus.NEW
            self.db.save_job(existing)
            return "updated"
        dup = self.db.find_duplicate(job)
        if dup:
            # Prefer the richer record (direct ATS link + full description).
            better_new = (len(job.description) > len(dup.description) + 200 and dup.status in
                          {JobStatus.NEW, JobStatus.SKIPPED, JobStatus.QUEUED_REVIEW, JobStatus.QUEUED_AUTO})
            if better_new:
                dup.description = job.description
                dup.apply_url = dup.apply_url or job.apply_url
                dup.status = JobStatus.NEW  # rescore with the richer description
                self.db.save_job(dup)
            job.status = JobStatus.DUPLICATE
            job.duplicate_of = dup.id
            self.db.save_job(job)
            return "duplicates"
        job.status = JobStatus.NEW
        self.db.save_job(job)
        self.db.log(f"New: {job.title} @ {job.company}", "discovery", job_id=job.id)
        return "new"

    def _expire_missing(self, scope: str, seen: set[str]) -> int:
        n = 0
        for j in self.db.stale_jobs(scope, seen, older_than=timedelta(minutes=1)):
            if j.status in ACTIVE_TERMINAL or j.status == JobStatus.EXPIRED:
                continue
            j.status = JobStatus.EXPIRED
            self.db.save_job(j)
            n += 1
        return n

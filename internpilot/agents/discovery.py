"""Job Discovery Agent: finds internships directly from employers, keeps them current, tracks closures.

Two kinds of input:

* The employer directory (table `employers`): one row per employer job board on an ATS with a public API
  (Greenhouse, Lever, Ashby, SmartRecruiters). Each board is read on its own schedule: boards with open internships
  (and the ones you added) every `interval_minutes`, quiet boards less often, failing boards with backoff. The
  directory grows from your own config, the companies you add, and the employers in the community list.
* Plain sources (`JobSource`): the community list's postings on systems without an API, JSON imports, the test
  fixture portal, and the optional browser-based Runway reader (off by default; not needed).

Timestamps kept per posting: posted_at (the employer's own date, never replaced by ours), discovered_at (first seen
by InternPilot), updated_at (content last changed), last_seen_at (last confirmed open). A posting closes only after
two successful reads of its board in a row miss it, at least six hours after it was last seen: a source that fails
or times out never closes anything.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import and_, func, or_, select, update

from ..config import Settings
from ..db import Database
from ..models import ACTIVE_TERMINAL, Job, JobStatus, clean_company, utcnow
from ..schema import employers, jobs
from ..security import sanitize_untrusted
from ..sources.ats_api import API_ATS, READERS, UA, Board, BoardResult
from ..sources.base import JobSource
from ..sources.other import FixtureSource, JSONImportSource
from .recovery import CircuitBreaker, with_retries, with_retries_async

log = logging.getLogger(__name__)

CLOSE_AFTER_MISSES = 2
CLOSE_MIN_AGE = timedelta(hours=6)
RESCORE = {JobStatus.NEW, JobStatus.SKIPPED, JobStatus.REJECTED}  # changed content is scored again only here


def build_sources(s: Settings, browser_factory=None) -> list[JobSource]:
    """Plain sources. Employer boards (greenhouse_boards, lever_companies, ashby_orgs in config) are seeded into the
    employer directory instead (DiscoveryAgent.seed_directory)."""
    d = s.discovery
    out: list[JobSource] = [JSONImportSource(p) for p in d.import_files]
    if d.fixture_url:
        out.append(FixtureSource(d.fixture_url))
    if d.runway.enabled and browser_factory is not None:
        from ..sources.other import RunwaySource

        out.append(RunwaySource(browser_factory, d.runway.start_url, d.runway.max_rows, d.runway.min_match_pct))
    return out


def content_hash(j: Job) -> str:
    basis = "\x1f".join([j.title, j.location, j.description, j.compensation, j.apply_url])
    return hashlib.sha1(basis.encode()).hexdigest()


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _dt(s: str | None) -> datetime | None:
    if not s:
        return None
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


class EmployerDirectory:
    """The employer directory in the database."""

    def __init__(self, db: Database):
        self.db = db

    def add(self, ats: str, token: str, name: str = "", origin: str = "user", careers_url: str = "") -> bool:
        """Add a board (case-insensitive on the board id). Returns True when it is new."""
        token = token.strip().strip("/")
        if ats not in API_ATS or not token:
            raise ValueError(f"unsupported board: {ats}:{token}")
        same = func.lower(employers.c.token) == token.lower()
        if ats == "eightfold" and name:  # one employer's Eightfold site can answer on two hosts (tenant + own domain)
            same = or_(same, func.lower(employers.c.name) == name.strip().lower())
        exists = self.db._all(select(employers.c.id, employers.c.enabled, employers.c.origin).where(
            employers.c.ats == ats, same))
        if exists:
            if origin == "user":  # adding it yourself re-enables it and keeps it on the frequent schedule
                self.db._exec(update(employers).where(employers.c.id == exists[0]["id"]).values(
                    enabled=1, origin="user", next_sync_at=None, failures=0))
            return False
        self.db._exec(employers.insert().values(
            name=name or token, ats=ats, token=token, careers_url=careers_url or None, origin=origin, enabled=1,
            created_at=_iso(utcnow()), failures=0))
        return True

    def get(self, emp_id: int) -> dict | None:
        rows = self.db._all(select(employers).where(employers.c.id == emp_id))
        return rows[0] if rows else None

    def due(self, now: datetime, limit: int = 400) -> list[dict]:
        E = employers.c
        q = (select(employers).where(E.enabled == 1, or_(E.next_sync_at.is_(None), E.next_sync_at <= _iso(now)))
             .order_by(E.next_sync_at.asc().nulls_first(), E.id).limit(limit))
        return self.db._all(q)

    def record(self, emp_id: int, now: datetime, next_at: datetime, ok: bool, error: str = "",
               result: BoardResult | None = None, name: str = "") -> None:
        vals: dict[str, Any] = {"last_attempt_at": _iso(now), "next_sync_at": _iso(next_at)}
        if ok:
            vals.update(last_success_at=_iso(now), failures=0, last_error=None)
            if result is not None:
                vals.update(postings=result.postings, internships=len(result.jobs) + len(result.unchanged))
            if name:
                vals["name"] = name
        else:
            vals.update(failures=employers.c.failures + 1, last_error=error[:300])
        self.db._exec(update(employers).where(employers.c.id == emp_id).values(**vals))

    def disable(self, emp_id: int, reason: str) -> None:
        self.db._exec(update(employers).where(employers.c.id == emp_id).values(enabled=0, last_error=reason[:300]))

    def set_enabled(self, emp_id: int, enabled: bool) -> None:
        self.db._exec(update(employers).where(employers.c.id == emp_id).values(
            enabled=int(enabled), next_sync_at=None, failures=0))

    def summary(self) -> dict[str, Any]:
        E = employers.c
        rows = self.db._all(select(E.ats, E.enabled, E.failures, E.internships, E.last_success_at))
        return {
            "employers": sum(1 for r in rows if r["enabled"]),
            "disabled": sum(1 for r in rows if not r["enabled"]),
            "failing": sum(1 for r in rows if r["enabled"] and (r["failures"] or 0) > 0),
            "with_internships": sum(1 for r in rows if r["enabled"] and (r["internships"] or 0) > 0),
            "never_read": sum(1 for r in rows if r["enabled"] and not r["last_success_at"]),
            "by_ats": {a: sum(1 for r in rows if r["ats"] == a and r["enabled"]) for a in API_ATS},
        }

    def page(self, q: str = "", problems: bool = False, offset: int = 0, limit: int = 100) -> dict[str, Any]:
        E = employers.c
        cond = []
        if q:
            pat = f"%{q.lower()}%"
            cond.append(or_(func.lower(E.name).like(pat), func.lower(E.token).like(pat)))
        if problems:
            cond.append(or_(E.failures > 0, E.enabled == 0))
        base = select(employers).where(and_(*cond)) if cond else select(employers)
        count = select(func.count().label("n")).select_from(base.subquery())
        rows = self.db._all(base.order_by(E.failures.desc(), E.internships.desc().nulls_last(), func.lower(E.name))
                            .offset(offset).limit(limit))
        return {"total": self.db._all(count)[0]["n"], "items": rows}


class DiscoveryAgent:
    def __init__(self, settings: Settings, db: Database, sources: list[JobSource],
                 directory: bool = False, community: Any = None,
                 client_factory: Callable[[], httpx.AsyncClient] | None = None):
        self.s = settings
        self.db = db
        self.sources = sources
        self.breaker = CircuitBreaker(threshold=3, cooldown_s=6 * 3600)
        self.directory = EmployerDirectory(db)
        self.use_directory = directory        # off when tests inject their own sources
        self.community = community            # sources.community.CommunityList, or None
        self.client_factory = client_factory or (lambda: httpx.AsyncClient(
            timeout=settings.discovery.request_timeout_s, headers=UA, follow_redirects=True,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8)))
        self.wanted = re.compile(settings.discovery.title_must_match, re.I)
        self._progress: dict[str, Any] = {}

    # ------------------------------------------------------------------ directory seeding
    def seed_directory(self) -> int:
        d = self.s.discovery
        n = 0
        for ats, tokens in (("greenhouse", d.greenhouse_boards), ("lever", d.lever_companies),
                            ("ashby", d.ashby_orgs), ("smartrecruiters", d.smartrecruiters_companies)):
            for t in tokens:
                n += self.directory.add(ats, t, origin="config")
        n += self.seed_from_postings()
        self.repair_generic_duplicates()
        self.repair_company_names()
        return n

    def rename_company(self, old: str, new: str, source: str | None = None) -> int:
        """Store an employer's proper name in place of a board slug or board title (postings and directory)."""
        new = clean_company(new)
        if not new or new == old:
            return 0
        cond = [jobs.c.company == old]
        if source:
            cond.append(jobs.c.source == source)
        n = self.db._exec(update(jobs).where(*cond).values(company=new)).rowcount or 0
        self.db._exec(update(employers).where(employers.c.name == old).values(name=new))
        return n

    def repair_company_names(self) -> int:
        """Board titles stored as company names before clean_company existed ("Raft Company Website")."""
        n = 0
        names = {r["company"] for r in self.db._all(select(jobs.c.company).distinct())}
        names |= {r["name"] for r in self.db._all(select(employers.c.name).distinct())}
        for old in names:
            if old and clean_company(old) != old:
                n += self.rename_company(old, clean_company(old))
        return n

    def adopt_names(self, names: dict[str, str]) -> int:
        """Names employers publish on their own job pages (found by the logo resolver: Lever's hiring organisation,
        Ashby's organisation) replace board slugs such as "palantir". Keys are logos.company_key values."""
        from ..logos import company_key

        n = 0
        for e in self.db._all(select(employers.c.name, employers.c.ats, employers.c.token)):
            name = e["name"] or ""
            if name.lower() != (e["token"] or "").lower():
                continue  # only slugs are replaced; a name someone typed or the board stated is kept
            better = names.get(company_key(name))
            if better and better.lower() != name.lower():
                n += self.rename_company(name, better, source=f"{e['ats']}:{e['token']}")
        return n

    def seed_from_postings(self) -> int:
        """Employer boards named by the links of postings already stored (the community list's postings), for job
        systems that gained a reader after those postings arrived. Only links the employer published are used."""
        from ..sources.ats_api import board_from_url
        from ..sources.community import SOURCE

        n = 0
        seen: set[tuple[str, str]] = set()
        rows = self.db._all(select(jobs.c.apply_url, jobs.c.url, jobs.c.company).where(jobs.c.source == SOURCE))
        for r in rows:
            b = board_from_url(r["url"] or r["apply_url"] or "")
            if b is None or (b.ats, b.token.lower()) in seen:
                continue
            seen.add((b.ats, b.token.lower()))
            n += self.directory.add(b.ats, b.token, (r["company"] or "").strip(), origin="community")
        return n

    def repair_generic_duplicates(self) -> int:
        """Undo duplicates that were made only because two different roles shared a generic careers link
        (before find_duplicate stopped matching such links). They are scored again as postings of their own."""
        from ..db import specific_url

        J = jobs.c
        prim = jobs.alias("p")
        rows = self.db._all(select(J.id, J.dedupe_key, J.apply_url, prim.c.dedupe_key.label("pkey"))
                            .select_from(jobs.join(prim, prim.c.id == J.duplicate_of))
                            .where(J.status == JobStatus.DUPLICATE.value, J.apply_url == prim.c.apply_url))
        n = 0
        for r in rows:
            if specific_url(r["apply_url"]) or r["dedupe_key"] == r["pkey"]:
                continue
            j = self.db.get_job(r["id"])
            if j is None:
                continue
            j.status, j.duplicate_of = JobStatus.NEW, None
            self.db.save_job(j, reason="not a duplicate: only a generic careers link was shared")
            n += 1
        if n:
            self.db.log(f"Discovery: {n} postings were wrongly marked duplicates (shared careers link); "
                        "they are listed again", "discovery")
        return n

    # ------------------------------------------------------------------ progress (shown on Explore)
    def _report(self, **kw: Any) -> None:
        self._progress.update(kw)
        self.db.set_state("discovery_progress", json.dumps(self._progress))

    # ------------------------------------------------------------------ the run
    def run(self, full: bool = False) -> dict:
        """One discovery pass: due employer boards (all of them when `full`), the community list when due, then the
        plain sources. Returns counts; the run's outcome is also kept for Settings (state `discovery_last_run`)."""
        started = time.time()
        stats = {"sources": 0, "fetched": 0, "new": 0, "changed": 0, "duplicates": 0, "expired": 0, "errors": 0,
                 "boards": 0, "board_errors": 0}
        self._progress = {"running": True, "started": started, "done": 0, "total": 0, "new": 0, "phase": "starting"}
        self._report()
        try:
            if self.s.discovery.catalog_db:
                # Multi-user beta: one catalog process reads every employer for everyone; this agent copies the
                # public listings from it (no requests to employers from here) and scores them for its own person.
                self._report(phase="shared catalog")
                try:
                    self._run_catalog(stats)
                except Exception as e:  # noqa: BLE001 - a missing or busy catalog never closes anything
                    stats["errors"] += 1
                    self.db.log(f"Discovery (shared catalog) failed: {type(e).__name__}: {e}", "discovery", "error")
            else:
                if self.use_directory:
                    try:
                        asyncio.run(self._run_directory(stats, full))
                    except Exception as e:  # noqa: BLE001 - the plain sources still run
                        stats["errors"] += 1
                        self.db.log(f"Discovery (employer boards) failed: {type(e).__name__}: {e}", "discovery", "error")
                self._report(phase="other sources")
                self._run_plain(stats)
        finally:
            took = round(time.time() - started, 1)
            ok = stats["errors"] == 0 and (stats["board_errors"] < max(5, stats["boards"] // 2))
            self.db.set_state("discovery_last_run", json.dumps({**stats, "finished": time.time(), "seconds": took,
                                                                 "ok": ok}))
            if ok:
                self.db.set_state("discovery_last_success", str(time.time()))
            self._progress.update(running=False, phase="done", finished=time.time())
            self._report()
        self.db.log(
            f"Discovery: {stats['fetched']} internship postings checked from {stats['boards']} employer boards and "
            f"{stats['sources']} other sources: {stats['new']} new, {stats['changed']} changed, {stats['expired']} "
            f"closed, {stats['board_errors'] + stats['errors']} source errors ({took:.0f}s)", "discovery", data=stats)
        return stats

    # ------------------------------------------------------------------ shared catalog (multi-user beta)
    CATALOG_COLS = ("id", "source", "external_id", "company", "title", "location", "remote", "description", "url",
                    "apply_url", "posted_at", "deadline", "discovered_at", "last_seen_at", "ats", "status", "flags",
                    "dedupe_key", "duplicate_of", "updated_at", "content_hash", "closed_at", "season", "compensation",
                    "workplace")

    def _catalog_rows(self) -> list[dict]:
        """Public listing columns only, read through a read-only connection: no score, status of an application or
        anything else about the catalog's own (empty) profile comes across."""
        from sqlalchemy import create_engine, text

        path = str(self.s.discovery.catalog_db)
        eng = getattr(self, "_catalog_engine", None)
        if eng is None:
            eng = create_engine(f"sqlite:///file:{path}?mode=ro&uri=true", connect_args={"uri": True})
            self._catalog_engine = eng
        with eng.connect() as conn:
            res = conn.execute(text(f"SELECT {', '.join(self.CATALOG_COLS)} FROM jobs "
                                    "WHERE duplicate_of IS NULL AND status != 'duplicate'"))
            return [dict(r._mapping) for r in res]

    def _run_catalog(self, stats: dict) -> None:
        if not Path(str(self.s.discovery.catalog_db)).exists():  # the first crawl hasn't finished yet
            self.db.log("Discovery: the shared listing catalog isn't built yet; checking again next run", "discovery")
            return
        rows = self._catalog_rows()
        stats["sources"] += 1
        stats["fetched"] += len(rows)
        now = utcnow()
        for r in rows:
            closed = bool(r["closed_at"]) or r["status"] == JobStatus.EXPIRED.value
            existing = self.db.get_job(r["id"])
            if closed:
                if existing and existing.closed_at is None and existing.status not in ACTIVE_TERMINAL:
                    existing.closed_at = _dt(r["closed_at"]) or now
                    if existing.status in {JobStatus.NEW, JobStatus.SKIPPED, JobStatus.REJECTED, JobStatus.QUEUED_REVIEW,
                                           JobStatus.QUEUED_AUTO, JobStatus.RETRY_SCHEDULED, JobStatus.FAILED}:
                        existing.status = JobStatus.EXPIRED
                        stats["expired"] += 1
                    self.db.save_job(existing)
                continue
            if existing and existing.content_hash and existing.content_hash == r["content_hash"]:
                self._confirm_open(existing.id, now)
                stats["updated"] = stats.get("updated", 0) + 1
                continue
            job = Job(id=r["id"], source=r["source"] or "catalog", external_id=r["external_id"] or "",
                      company=r["company"], title=r["title"], location=r["location"] or "",
                      remote=bool(r["remote"]), description=r["description"] or "", url=r["url"] or "",
                      apply_url=r["apply_url"] or "", posted_at=_dt(r["posted_at"]), deadline=_dt(r["deadline"]),
                      ats=r["ats"] or "unknown", flags=json.loads(r["flags"] or "[]"),
                      season=r["season"] or "", compensation=r["compensation"] or "", workplace=r["workplace"] or "")
            result = self.ingest(job)
            stats[result] = stats.get(result, 0) + 1
            if result == "new" and r["discovered_at"]:
                # When InternPilot first found it, not when this account first copied it: an old listing never
                # looks newly found because a new user joined.
                self.db._exec(update(jobs).where(jobs.c.id == job.id).values(discovered_at=r["discovered_at"]))

    def _run_plain(self, stats: dict) -> None:
        for src in self.sources:
            scope = src.scope()
            if not self.breaker.allow(scope):
                continue
            try:
                found = with_retries(src.fetch, attempts=3,
                                     on_retry=lambda i, e, d, scope=scope: self.db.log(  # type: ignore[misc]
                                         f"{scope}: retry {i} in {d:.0f}s ({e})", "discovery", "warn"))
                self.breaker.success(scope)
            except Exception as e:  # noqa: BLE001 - one bad source never stops the run
                self.breaker.failure(scope)
                stats["errors"] += 1
                self.db.log(f"{scope}: fetch failed: {e}", "discovery", "error")
                continue
            stats["sources"] += 1
            stats["fetched"] += len(found)
            seen = set()
            for job in found:
                seen.add(job.id)
                r = self.ingest(job)
                stats[r] = stats.get(r, 0) + 1
            stats["expired"] += self._close_missing(scope, seen)

    async def _run_directory(self, stats: dict, full: bool) -> None:
        interval = timedelta(minutes=self.s.discovery.interval_minutes)
        async with self.client_factory() as client:
            if self.community is not None and (full or self._community_due()):
                self._report(phase="community list")
                await self._read_community(client, stats)
            now = utcnow()
            due = self.directory.due(datetime.max.replace(tzinfo=timezone.utc) if full else now,
                                     limit=5000 if full else self.s.discovery.max_boards_per_run)
            self._report(phase="employer boards", total=len(due), done=0)
            sem = asyncio.Semaphore(self.s.discovery.concurrency)
            hosts: dict[str, asyncio.Semaphore] = {a: asyncio.Semaphore(4) for a in API_ATS}

            async def one(emp: dict) -> tuple[dict, BoardResult | None, BaseException | None]:
                async with sem, hosts[emp["ats"]]:
                    known = self._known(f"{emp['ats']}:{emp['token']}")
                    board = Board(emp["ats"], emp["token"], emp["name"])
                    try:
                        res = await with_retries_async(
                            lambda: READERS[emp["ats"]](client, board, self.wanted, known), attempts=3, base=2.0)
                        return emp, res, None
                    except Exception as e:  # noqa: BLE001
                        return emp, None, e

            for fut in asyncio.as_completed([one(e) for e in due]):
                emp, res, err = await fut
                self._finish_board(emp, res, err, stats, interval)
                self._progress["done"] = self._progress.get("done", 0) + 1
                self._progress["new"] = stats["new"]
                if self._progress["done"] % 10 == 0 or self._progress["done"] == len(due):
                    self._report()

    def _finish_board(self, emp: dict, res: BoardResult | None, err: BaseException | None, stats: dict,
                      interval: timedelta) -> None:
        now = utcnow()
        scope = f"{emp['ats']}:{emp['token']}"
        stats["boards"] += 1
        if err is not None or res is None:
            stats["board_errors"] += 1
            code = err.response.status_code if isinstance(err, httpx.HTTPStatusError) else None
            msg = f"HTTP {code}" if code else f"{type(err).__name__}: {err}"[:200]
            failures = (emp.get("failures") or 0) + 1
            if code == 404 and failures >= 3:
                self.directory.record(emp["id"], now, now + timedelta(days=7), ok=False, error=msg)
                self.directory.disable(emp["id"], f"Board not found {failures} times in a row (HTTP 404)")
                return
            backoff = min(timedelta(hours=24), interval * (2 ** min(failures, 6)))
            self.directory.record(emp["id"], now, now + backoff, ok=False, error=msg)
            return
        seen: set[str] = set()
        for job in res.jobs:
            if not job.company or job.company == emp["token"]:
                job.company = res.company or emp["name"] or job.company
            if emp["name"] and emp["name"] != emp["token"] and job.company.lower() == emp["token"].lower():
                job.company = emp["name"]  # a proper name already learned for this board beats its slug
            job.company = clean_company(job.company)
            seen.add(job.id)
            r = self.ingest(job)
            stats[r] = stats.get(r, 0) + 1
        for ext in res.unchanged:
            jid = Job(source=scope, external_id=ext, company="-", title="-").id
            seen.add(jid)
            self._confirm_open(jid, now)
        stats["fetched"] += len(res.jobs) + len(res.unchanged)
        stats["expired"] += self._close_missing(scope, seen)
        hot = bool(res.jobs or res.unchanged) or emp.get("origin") in {"user", "config"}
        nxt = now + (interval if hot else min(interval * 6, timedelta(hours=12)))
        name = clean_company(res.company) if res.company and emp["name"] in ("", emp["token"]) else ""
        self.directory.record(emp["id"], now, nxt, ok=True, result=res, name=name)

    def _known(self, scope: str) -> dict[str, datetime | None]:
        """External ids already stored for this board, with when their content last changed."""
        rows = self.db._all(select(jobs.c.external_id, jobs.c.updated_at, jobs.c.description).where(jobs.c.source == scope))
        return {r["external_id"]: _dt(r["updated_at"]) for r in rows if r["description"]}

    def _community_due(self) -> bool:
        last = float(self.db.get_state("community_last_read") or 0)
        return time.time() - last >= self.s.discovery.community_interval_minutes * 60

    async def _read_community(self, client: httpx.AsyncClient, stats: dict) -> None:
        from ..sources.community import SOURCE

        try:
            res = await self.community.read(client)
        except Exception as e:  # noqa: BLE001
            stats["errors"] += 1
            self.db.set_state("community_last_error", f"{type(e).__name__}: {e}"[:300])
            self.db.log(f"Community list: read failed: {type(e).__name__}: {e}", "discovery", "error")
            return
        self.db.set_state("community_last_read", str(time.time()))
        self.db.set_state("community_last_error", "")
        if res.not_modified:
            return
        added = sum(self.directory.add(b.ats, b.token, b.name, origin="community") for b in res.boards)
        stats["sources"] += 1
        stats["fetched"] += len(res.jobs)
        seen = set(res.linked_ids)
        for job in res.jobs:
            job.company = clean_company(job.company)
            seen.add(job.id)
            r = self.ingest(job)
            stats[r] = stats.get(r, 0) + 1
        if not res.unresolved:  # only a complete read may close listings
            stats["expired"] += self._close_missing(SOURCE, seen)
        self.db.set_state("community_stats", json.dumps({"listings": res.listings, "boards": len(res.boards),
                                                         "boards_added": added, "postings": len(res.jobs),
                                                         "unresolved": res.unresolved}))
        if added:
            self.db.log(f"Employer directory: {added} employer job boards added from the community list", "discovery")

    # ------------------------------------------------------------------ one posting
    def ingest(self, job: Job) -> str:
        """Insert or refresh a posting. Returns 'new' | 'changed' | 'updated' (seen again) | 'duplicates'."""
        job.description, flags = sanitize_untrusted(job.description)
        job.flags = sorted(set(job.flags + flags))
        job.content_hash = content_hash(job)
        now = utcnow()
        existing = self.db.get_job(job.id)
        if existing:
            existing.last_seen_at = now
            existing.missing_count = 0
            existing.closed_at = None
            if existing.status == JobStatus.EXPIRED:
                existing.status = JobStatus.NEW
            changed = bool(existing.content_hash) and existing.content_hash != job.content_hash and bool(job.description)
            if changed or (not existing.content_hash and job.description and
                           len(job.description) > len(existing.description)):
                existing.description = job.description or existing.description
                existing.title, existing.location = job.title or existing.title, job.location or existing.location
                existing.compensation = job.compensation or existing.compensation
                existing.updated_at = now
                if existing.status in RESCORE:
                    existing.status = JobStatus.NEW  # scored again (cheap rules first; the AI only if borderline)
            for f in ("season", "workplace"):
                if getattr(job, f) and not getattr(existing, f):
                    setattr(existing, f, getattr(job, f))
            existing.posted_at = existing.posted_at or job.posted_at
            existing.apply_url = existing.apply_url or job.apply_url
            existing.content_hash = job.content_hash
            existing.flags = sorted(set(existing.flags + job.flags))
            self.db.save_job(existing)
            return "changed" if changed else "updated"
        job.discovered_at = now
        job.last_seen_at = now
        job.updated_at = now
        dup = self.db.find_duplicate(job)
        if dup:
            # Prefer the richer record (direct ATS link + full description).
            better_new = (len(job.description) > len(dup.description) + 200 and dup.status in
                          {JobStatus.NEW, JobStatus.SKIPPED, JobStatus.QUEUED_REVIEW, JobStatus.QUEUED_AUTO})
            if better_new:
                dup.description = job.description
                dup.apply_url = dup.apply_url or job.apply_url
                dup.updated_at = now
                dup.status = JobStatus.NEW  # rescore with the richer description
            dup.last_seen_at = now
            dup.missing_count = 0
            self.db.save_job(dup)
            job.status = JobStatus.DUPLICATE
            job.duplicate_of = dup.id
            self.db.save_job(job)
            return "duplicates"
        job.status = JobStatus.NEW
        self.db.save_job(job)
        self.db.log(f"New: {job.title} @ {job.company}", "discovery", job_id=job.id)
        return "new"

    def _confirm_open(self, job_id: str, now: datetime) -> None:
        """A board listed this posting again with unchanged content: confirm it, reopen it if it had closed."""
        j = self.db.get_job(job_id)
        if j is None:
            return
        if j.status == JobStatus.EXPIRED or j.closed_at is not None:
            j.status = JobStatus.NEW if j.status == JobStatus.EXPIRED else j.status
            j.closed_at, j.missing_count, j.last_seen_at = None, 0, now
            self.db.save_job(j)
            return
        self.db._exec(update(jobs).where(jobs.c.id == job_id).values(last_seen_at=_iso(now), missing_count=0))
        if j.duplicate_of is None:
            return
        self.db._exec(update(jobs).where(jobs.c.id == j.duplicate_of).values(last_seen_at=_iso(now), missing_count=0))

    def _close_missing(self, scope: str, seen: set[str]) -> int:
        """After a successful read of `scope`: postings it no longer lists move one step toward closed."""
        n = 0
        now = utcnow()
        for j in self.db.stale_jobs(scope, seen, older_than=timedelta(0)):
            if j.status in ACTIVE_TERMINAL or j.status == JobStatus.EXPIRED:
                continue
            j.missing_count += 1
            if j.missing_count >= CLOSE_AFTER_MISSES and now - (j.last_seen_at or now) >= CLOSE_MIN_AGE:
                if j.status in {JobStatus.APPLYING, JobStatus.SUBMIT_UNCERTAIN, JobStatus.DRY_RUN_OK,
                                JobStatus.NEEDS_INPUT, JobStatus.NEEDS_HUMAN, JobStatus.NEEDS_LOGIN}:
                    j.closed_at = now  # keep its application state; just note the employer took it down
                else:
                    j.status = JobStatus.EXPIRED
                    j.closed_at = now
                    n += 1
            self.db.save_job(j)
        return n

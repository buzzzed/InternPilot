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

from ..classify import CANDIDATE, classify
from ..config import Settings
from ..db import Database
from ..models import ACTIVE_TERMINAL, Job, JobStatus, clean_company, utcnow
from ..schema import employer_syncs, employers, jobs
from ..security import sanitize_untrusted
from ..sources import policy
from ..sources.ats_api import API_ATS, READERS, UA, Board, BoardResult
from ..sources.base import JobSource
from ..sources.other import FixtureSource, JSONImportSource
from .recovery import CircuitBreaker, with_retries, with_retries_async

log = logging.getLogger(__name__)

CLOSE_AFTER_MISSES = 2
CLOSE_MIN_AGE = timedelta(hours=6)
# Monitoring tiers (minutes between reads). Priority employers (the directory's major employers in every field)
# are read every 20 minutes; employers with open internships, or with a new one in the last week (recruiting
# season), hourly or faster; quiet ones every 4 hours. A board never read before is read at once.
PRIORITY_MINUTES = 20
RECRUITING_MINUTES = 30
QUIET_HOURS = 4
SYNC_LOG_DAYS = 14
STALE_CATALOG = timedelta(hours=3)        # a shared catalog not refreshed for this long is reported as stale
FLAG_EMPTY_AFTER = 3                      # successful reads in a row with no internships after having several
TOKENLESS = {"amazon", "apple", "google", "janestreet"}   # one employer per reader: no board id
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

    def add(self, ats: str, token: str, name: str = "", origin: str = "user", careers_url: str = "",
            facts: dict[str, Any] | None = None) -> bool:
        """Add a board (case-insensitive on the board id). Returns True when it is new. `facts` are directory facts
        (tier, domain, industry, aliases, university_url, limitations, employer_key) stored on the row."""
        token = token.strip().strip("/")
        if ats not in API_ATS or (not token and ats not in TOKENLESS):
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
            if facts:  # the verified directory's facts and canonical name replace a slug or board title
                vals = {k: v for k, v in facts.items() if v not in (None, "")}
                if name and origin == "directory":
                    vals["name"] = name
                self.db._exec(update(employers).where(employers.c.id == exists[0]["id"]).values(**vals))
            return False
        self.db._exec(employers.insert().values(
            name=name or token or ats, ats=ats, token=token, careers_url=careers_url or None, origin=origin, enabled=1,
            created_at=_iso(utcnow()), failures=0, **{k: v for k, v in (facts or {}).items() if v not in (None, "")}))
        return True

    def get(self, emp_id: int) -> dict | None:
        rows = self.db._all(select(employers).where(employers.c.id == emp_id))
        return rows[0] if rows else None

    def due(self, now: datetime, limit: int = 400) -> list[dict]:
        E = employers.c
        # Never read first, then priority employers, then the most overdue: a large backlog of quiet boards never
        # holds back a priority employer.
        from sqlalchemy import case

        prio = case((E.tier == "priority", 0), else_=1)
        q = (select(employers).where(E.enabled == 1, or_(E.next_sync_at.is_(None), E.next_sync_at <= _iso(now)))
             .order_by(E.next_sync_at.is_(None).desc(), prio, E.next_sync_at.asc(), E.id).limit(limit))
        return self.db._all(q)

    def record(self, emp_id: int, now: datetime, next_at: datetime, ok: bool, error: str = "",
               result: BoardResult | None = None, name: str = "", internships: int | None = None,
               ms: int | None = None, new: int = 0, prev: dict | None = None) -> None:
        """Store a read's outcome, its health facts, a sync-log row, and a flag when the board looks broken:
        failing repeatedly, or suddenly listing nothing after it had several internships."""
        prev = prev or {}
        vals: dict[str, Any] = {"last_attempt_at": _iso(now), "next_sync_at": _iso(next_at), "last_ms": ms}
        flag = None
        if ok:
            vals.update(last_success_at=_iso(now), failures=0, last_error=None)
            if result is not None:
                if not result.not_modified:
                    vals.update(postings=result.postings)
                vals["etag"] = result.etag or None
                vals["internships"] = internships
                if internships:
                    vals.update(empty_streak=0, last_nonempty_at=_iso(now))
                else:
                    streak = (prev.get("empty_streak") or 0) + 1
                    vals["empty_streak"] = streak
                    if streak >= FLAG_EMPTY_AFTER and (prev.get("internships") or 0) >= 3:
                        flag = f"stopped listing internships (had {prev.get('internships')})"
                    elif streak >= FLAG_EMPTY_AFTER and str(prev.get("flag") or "").startswith("stopped listing"):
                        flag = prev.get("flag")
                if result.partial:
                    flag = flag or f"partial read: {internships} of the {result.postings} the site states"
            if name:
                vals["name"] = name
        else:
            failures = (prev.get("failures") or 0) + 1
            vals.update(failures=employers.c.failures + 1, last_error=error[:300])
            if failures >= 3:
                flag = f"failing ({failures} reads in a row): {error[:120]}"
        vals["flag"] = flag
        self.db._exec(update(employers).where(employers.c.id == emp_id).values(**vals))
        self.db._exec(employer_syncs.insert().values(
            employer_id=emp_id, at=_iso(now), ok=int(ok), ms=ms, internships=internships, new=new,
            not_modified=int(bool(result and result.not_modified)), error=(error or None) and error[:200]))

    def disable(self, emp_id: int, reason: str) -> None:
        self.db._exec(update(employers).where(employers.c.id == emp_id).values(enabled=0, last_error=reason[:300]))

    def set_enabled(self, emp_id: int, enabled: bool) -> None:
        self.db._exec(update(employers).where(employers.c.id == emp_id).values(
            enabled=int(enabled), next_sync_at=None, failures=0))

    def summary(self) -> dict[str, Any]:
        E = employers.c
        rows = self.db._all(select(E.ats, E.enabled, E.failures, E.internships, E.last_success_at, E.flag, E.tier))
        return {
            "employers": sum(1 for r in rows if r["enabled"]),
            "disabled": sum(1 for r in rows if not r["enabled"]),
            "failing": sum(1 for r in rows if r["enabled"] and (r["failures"] or 0) > 0),
            "with_internships": sum(1 for r in rows if r["enabled"] and (r["internships"] or 0) > 0),
            "never_read": sum(1 for r in rows if r["enabled"] and not r["last_success_at"]),
            "flagged": sum(1 for r in rows if r["enabled"] and r["flag"]),
            "priority": sum(1 for r in rows if r["enabled"] and r["tier"] == "priority"),
            "by_ats": {a: sum(1 for r in rows if r["ats"] == a and r["enabled"]) for a in API_ATS},
        }

    def prune_log(self, now: datetime) -> None:
        self.db._exec(employer_syncs.delete().where(employer_syncs.c.at < _iso(now - timedelta(days=SYNC_LOG_DAYS))))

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
            timeout=settings.discovery.request_timeout_s, headers=UA, follow_redirects=True, event_hooks=policy.ASYNC_HOOKS,
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8)))
        # The configured title test, widened by classify.CANDIDATE (student, co-op, summer analyst, placement...):
        # the readers fetch details for these, and classify() decides what each one is.
        self.wanted = re.compile(f"(?:{settings.discovery.title_must_match})|(?:{CANDIDATE.pattern})", re.I)
        self._progress: dict[str, Any] = {}
        self._aliases: dict[str, str] | None = None

    # ------------------------------------------------------------------ directory seeding
    def seed_directory(self) -> int:
        d = self.s.discovery
        n = 0
        for ats, tokens in (("greenhouse", d.greenhouse_boards), ("lever", d.lever_companies),
                            ("ashby", d.ashby_orgs), ("smartrecruiters", d.smartrecruiters_companies)):
            for t in tokens:
                n += self.directory.add(ats, t, origin="config")
        if self.use_directory or self.s.discovery.directory:
            n += self.seed_verified()
        n += self.seed_from_postings()
        self.repair_generic_duplicates()
        self.repair_company_names()
        return n

    def seed_verified(self) -> int:
        """Employers from the verified directory (sources/employers.yaml): every supported source becomes a board
        with the employer's canonical name, tier, domain and industry. Unsupported employers stay in the YAML only
        (the companies page lists them with the reason)."""
        from ..sources import directory

        n = 0
        for e in directory.load():
            for src in e.supported:
                if src.ats not in API_ATS:
                    continue
                facts = {"tier": e.tier, "domain": e.domain or None, "industry": e.industry,
                         "aliases": json.dumps(e.aliases) if e.aliases else None,
                         "university_url": e.university_url or None, "limitations": e.limitations or None,
                         "employer_key": e.name}
                try:
                    n += self.directory.add(src.ats, src.token, e.name, origin="directory",
                                            careers_url=e.careers_url, facts=facts)
                except ValueError:
                    continue
        return n

    def canonical_company(self, name: str) -> str:
        from ..sources import directory

        if self._aliases is None:
            self._aliases = directory.alias_index()
        return directory.canonical(name, self._aliases)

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
        from ..models import make_dedupe_key

        # Keys written before the term was part of them ("Spring 2027 …" and "Summer 2027 …" collided).
        for r in self.db._all(select(J.id, J.company, J.title, J.location, J.dedupe_key)):
            key = make_dedupe_key(r["company"], r["title"], r["location"])
            if key != r["dedupe_key"]:
                self.db._exec(update(jobs).where(J.id == r["id"]).values(dedupe_key=key))
        rows = self.db._all(select(J.id, J.dedupe_key, J.apply_url, J.source, J.external_id,
                                   prim.c.dedupe_key.label("pkey"), prim.c.apply_url.label("purl"),
                                   prim.c.source.label("psource"), prim.c.external_id.label("pext"))
                            .select_from(jobs.join(prim, prim.c.id == J.duplicate_of))
                            .where(J.status == JobStatus.DUPLICATE.value))
        n = 0
        for r in rows:
            same_board = (r["source"] == r["psource"] and r["external_id"] and r["pext"]
                          and r["external_id"] != r["pext"])     # two requisitions on one board
            kparts, pparts = (r["dedupe_key"] or "").split("|"), (r["pkey"] or "").split("|")
            other_term = kparts != pparts and kparts[:3] == pparts[:3]     # only the term differs
            generic_link = (kparts != pparts and r["apply_url"] == r["purl"] and not specific_url(r["apply_url"]))
            if not (same_board or other_term or generic_link):
                continue
            j = self.db.get_job(r["id"])
            if j is None:
                continue
            j.status, j.duplicate_of = JobStatus.NEW, None
            self.db.save_job(j, reason="not a duplicate: a different position")
            n += 1
        if n:
            self.db.log(f"Discovery: {n} postings were wrongly marked duplicates (shared careers link, another "
                        "term or another requisition on the same board); they are listed again", "discovery")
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
                    "workplace", "kind", "kind_confidence", "source_confidence")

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
                                    "WHERE duplicate_of IS NULL AND status != 'duplicate' "
                                    "AND (kind IS NULL OR kind IN ('internship', 'uncertain'))"))
            rows = [dict(r._mapping) for r in res]
            try:
                last = conn.execute(text("SELECT value FROM state WHERE key = 'discovery_last_success'")).scalar()
            except Exception:  # noqa: BLE001 - an older catalog without the state row
                last = None
        self._catalog_last_success = float(last) if last else None
        return rows

    def _run_catalog(self, stats: dict) -> None:
        if not Path(str(self.s.discovery.catalog_db)).exists():  # the first crawl hasn't finished yet
            self.db.log("Discovery: the shared listing catalog isn't built yet; checking again next run", "discovery")
            return
        rows = self._catalog_rows()
        stats["sources"] += 1
        stats["fetched"] += len(rows)
        now = utcnow()
        last = self._catalog_last_success
        self.db.set_state("catalog_last_success", str(last or ""))
        if last is None or time.time() - last > STALE_CATALOG.total_seconds():
            # Copying a stale catalog must not look like a fresh check of the employers.
            stats["errors"] += 1
            age = f"{(time.time() - last) / 3600:.1f} h old" if last else "never completed a pass"
            self.db.log(f"Discovery: the shared listing catalog is stale ({age}); its listings are copied, but "
                        "this pass doesn't count as a successful check", "discovery", "warn")
        J = jobs.c
        mine = {r["id"]: r for r in self.db._all(select(J.id, J.content_hash, J.closed_at, J.last_seen_at, J.status))}
        for r in rows:
            closed = bool(r["closed_at"]) or r["status"] == JobStatus.EXPIRED.value
            m = mine.get(r["id"])
            if m is not None and not closed and m["content_hash"] and m["content_hash"] == r["content_hash"] \
                    and not m["closed_at"] and m["status"] != JobStatus.EXPIRED.value:
                # Unchanged and open: carry over when the employer's source last confirmed it (never "now").
                if r["last_seen_at"] and r["last_seen_at"] != m["last_seen_at"]:
                    self.db._exec(update(jobs).where(J.id == r["id"]).values(last_seen_at=r["last_seen_at"],
                                                                              missing_count=0))
                stats["updated"] = stats.get("updated", 0) + 1
                continue
            existing = self.db.get_job(r["id"]) if m is not None else None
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
                self._confirm_open(existing.id, _dt(r["last_seen_at"]) or now)   # a closed listing reopened
                stats["updated"] = stats.get("updated", 0) + 1
                continue
            job = Job(id=r["id"], source=r["source"] or "catalog", external_id=r["external_id"] or "",
                      company=r["company"], title=r["title"], location=r["location"] or "",
                      remote=bool(r["remote"]), description=r["description"] or "", url=r["url"] or "",
                      apply_url=r["apply_url"] or "", posted_at=_dt(r["posted_at"]), deadline=_dt(r["deadline"]),
                      ats=r["ats"] or "unknown", flags=json.loads(r["flags"] or "[]"),
                      season=r["season"] or "", compensation=r["compensation"] or "", workplace=r["workplace"] or "",
                      kind=r.get("kind") or "internship", kind_confidence=r.get("kind_confidence"),
                      source_confidence=r.get("source_confidence") or "")
            result = self.ingest(job, classified=True)
            stats[result] = stats.get(result, 0) + 1
            # Source facts come from the catalog, not from this copy: when InternPilot first found it (an old
            # listing never looks new because a new user joined), and when the employer last confirmed it.
            vals = {k: r[k] for k in ("discovered_at", "last_seen_at") if r.get(k)}
            if result == "new" and r.get("updated_at"):
                vals["updated_at"] = r["updated_at"]
            if result != "new":
                vals.pop("discovered_at", None)
            if vals:
                self.db._exec(update(jobs).where(jobs.c.id == job.id).values(**vals))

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
            hosts: dict[str, asyncio.Semaphore] = {a: asyncio.Semaphore(1 if a in TOKENLESS else 4) for a in API_ATS}
            self.directory.prune_log(now)

            async def one(emp: dict) -> tuple[dict, BoardResult | None, BaseException | None]:
                async with sem, hosts[emp["ats"]]:
                    known = self._known(self._scope(emp))
                    board = Board(emp["ats"], emp["token"], emp["name"], etag=emp.get("etag") or "")
                    t0 = time.monotonic()
                    try:
                        res = await with_retries_async(
                            lambda: READERS[emp["ats"]](client, board, self.wanted, known), attempts=3, base=2.0)
                        emp["_ms"] = int((time.monotonic() - t0) * 1000)
                        return emp, res, None
                    except Exception as e:  # noqa: BLE001
                        emp["_ms"] = int((time.monotonic() - t0) * 1000)
                        return emp, None, e

            for fut in asyncio.as_completed([one(e) for e in due]):
                emp, res, err = await fut
                self._finish_board(emp, res, err, stats, interval)
                self._progress["done"] = self._progress.get("done", 0) + 1
                self._progress["new"] = stats["new"]
                if self._progress["done"] % 10 == 0 or self._progress["done"] == len(due):
                    self._report()

    @staticmethod
    def _scope(emp: dict) -> str:
        return f"{emp['ats']}:{emp['token']}" if emp["token"] else emp["ats"]

    def next_read(self, emp: dict, now: datetime, internships: int, interval: timedelta) -> datetime:
        """When to read this board again: priority employers every PRIORITY_MINUTES, boards with a new internship in
        the last week (recruiting season) every RECRUITING_MINUTES, boards with open internships (or that you
        added) every `interval`, quiet boards every QUIET_HOURS."""
        if emp.get("tier") == "priority":
            gap = timedelta(minutes=PRIORITY_MINUTES)
        elif internships and self._recently_new(self._scope(emp), now):
            gap = min(interval, timedelta(minutes=RECRUITING_MINUTES))
        elif internships or emp.get("origin") in {"user", "config"}:
            gap = interval
        else:
            gap = max(interval, timedelta(hours=QUIET_HOURS))
        return now + gap

    def _recently_new(self, scope: str, now: datetime) -> bool:
        J = jobs.c
        return bool(self.db._all(select(J.id).where(J.source == scope, J.discovered_at >= _iso(now - timedelta(days=7)))
                                 .limit(1)))

    def _finish_board(self, emp: dict, res: BoardResult | None, err: BaseException | None, stats: dict,
                      interval: timedelta) -> None:
        now = utcnow()
        scope = self._scope(emp)
        stats["boards"] += 1
        ms = emp.get("_ms")
        if err is not None or res is None:
            stats["board_errors"] += 1
            code = err.response.status_code if isinstance(err, httpx.HTTPStatusError) else None
            msg = f"HTTP {code}" if code else f"{type(err).__name__}: {err}"[:200]
            failures = (emp.get("failures") or 0) + 1
            if code == 404 and failures >= 3:
                self.directory.record(emp["id"], now, now + timedelta(days=7), ok=False, error=msg, ms=ms, prev=emp)
                self.directory.disable(emp["id"], f"Board not found {failures} times in a row (HTTP 404)")
                return
            backoff = min(timedelta(hours=24), interval * (2 ** min(failures, 6)))
            self.directory.record(emp["id"], now, now + backoff, ok=False, error=msg, ms=ms, prev=emp)
            return
        seen: set[str] = set()
        new_before = stats.get("new", 0)
        if res.not_modified:
            # HTTP 304: the board's list is exactly as at the last read. Everything still open there stays open.
            stats["not_modified"] = stats.get("not_modified", 0) + 1
            J = jobs.c
            for r in self.db._all(select(J.id).where(J.source == scope, J.closed_at.is_(None),
                                                     J.missing_count == 0, J.status != JobStatus.EXPIRED.value)):
                seen.add(r["id"])
                self.db._exec(update(jobs).where(J.id == r["id"]).values(last_seen_at=_iso(now)))
            internships = emp.get("internships") or 0
        else:
            for job in res.jobs:
                if not job.company or job.company == emp["token"]:
                    job.company = res.company or emp["name"] or job.company
                if emp["name"] and emp["name"] != emp["token"] and job.company.lower() == emp["token"].lower():
                    job.company = emp["name"]  # a proper name already learned for this board beats its slug
                if emp.get("origin") == "directory" and emp["name"]:
                    job.company = emp["name"]  # the verified directory's canonical name
                job.company = clean_company(job.company)
                seen.add(job.id)
                outcome = self.ingest(job)
                stats[outcome] = stats.get(outcome, 0) + 1
            for ext in res.unchanged:
                jid = Job(source=scope, external_id=ext, company="-", title="-").id
                seen.add(jid)
                self._confirm_open(jid, now)
            stats["fetched"] += len(res.jobs) + len(res.unchanged)
            internships = self._listed_count(scope, seen)
        stats["expired"] += self._close_missing(scope, seen)
        name = clean_company(res.company) if res.company and emp["name"] in ("", emp["token"]) else ""
        self.directory.record(emp["id"], now, self.next_read(emp, now, internships, interval), ok=True, result=res,
                              name=name, internships=internships, ms=ms, new=stats.get("new", 0) - new_before,
                              prev=emp)

    def _listed_count(self, scope: str, ids: set[str]) -> int:
        """How many of the board's current postings are internships (or possibly one), not new-grad roles."""
        if not ids:
            return 0
        J = jobs.c
        n = 0
        idl = list(ids)
        for i in range(0, len(idl), 500):
            n += self.db._one(select(func.count().label("n")).where(
                J.id.in_(idl[i:i + 500]), or_(J.kind.is_(None), J.kind.in_(("internship", "uncertain")))))["n"]
        return n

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
    def ingest(self, job: Job, classified: bool = False) -> str:
        """Insert or refresh a posting. Returns 'new' | 'changed' | 'updated' (seen again) | 'duplicates'.
        Every posting is classified here (classify.py), independently of any candidate."""
        job.company = self.canonical_company(job.company)
        if not classified:
            c = classify(job.title, job.description)
            job.kind, job.kind_confidence = c.kind, c.confidence
            job.season = job.season or c.season
        if not job.source_confidence:
            src = job.source.split(":")[0]
            job.source_confidence = ("community" if src == "community" else
                                     "import" if src in {"import", "manual", "fixture", "runway"} else "official")
        job.dedupe_key = ""
        job.model_post_init(None)   # recompute the dedupe key from the canonical company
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
            if changed or existing.kind_confidence is None or classified:
                existing.kind, existing.kind_confidence = job.kind, job.kind_confidence
            existing.source_confidence = existing.source_confidence or job.source_confidence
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

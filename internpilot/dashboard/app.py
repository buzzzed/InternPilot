"""Local dashboard: FastAPI JSON API, a Server-Sent Events stream, and the React app (web/, built into static/dist).

Every route is a thin layer over the database and the existing agents. State changes go through the same
lifecycle rules as the agent (`Database.set_job_status` validates every transition), so nothing here can move a
job somewhere the state machine forbids, re-submit a role, or switch live submissions on without the gate in
manage.py.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import Body, FastAPI, File, HTTPException, Query, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..core import lifecycle
from ..core.lifecycle import InvalidTransition
from ..events import EventDispatcher, Redactor, profile_secrets, sse
from ..logos import LogoStore, company_key, display_name
from ..models import JobStatus
from . import manage, queries
from .auth import CloudAuth, TooManyAttempts, login_page, setup_page
from .metrics import MetricsSampler
from .security import COOKIE, DashboardGuard, load_secret, set_session_cookie

STATIC = Path(__file__).parent / "static"
DIST = STATIC / "dist"
FALLBACK = """<!doctype html><meta charset="utf-8"><title>InternPilot</title>
<body style="font:14px system-ui;background:#0b0b0d;color:#ddd;padding:40px">
<h1>InternPilot</h1><p>The dashboard has not been built yet. Run:</p>
<pre>cd web &amp;&amp; npm ci &amp;&amp; npm run build</pre><p>The JSON API is available under <code>/api</code>.</p>"""


class DraftDisplayIn(BaseModel):
    snapshot: str | None = Field(..., max_length=64)


class ReceiptLocationIn(BaseModel):
    city: str = Field(max_length=100)


class AnswerIn(BaseModel):
    answer: str = Field(min_length=1, max_length=5000)


class BulkIn(BaseModel):
    ids: list[str] = Field(max_length=500)
    action: str


class ActionIn(BaseModel):
    action: str


class ApplyIn(BaseModel):
    """Apply to these ids (Apply / Apply Selected), or to every eligible job matching the filters (Apply All)."""
    ids: list[str] | None = Field(None, max_length=2000)
    q: str | None = Field(None, max_length=200)
    status: list[str] | None = None
    ats: list[str] | None = None
    min_score: float | None = None
    company: str | None = Field(None, max_length=200)
    role: str | None = Field(None, max_length=40)
    location: str | None = Field(None, max_length=200)
    season: str | None = Field(None, max_length=40)
    posted_days: int | None = Field(None, ge=1, le=365)
    found_after: str | None = Field(None, max_length=40)
    kind: str | None = Field(None, max_length=20)
    industry: str | None = Field(None, max_length=60)
    preview: bool = False

    def filters(self):  # noqa: ANN201
        return queries.Filters(q=self.q, status=self.status, ats=self.ats, min_score=self.min_score,
                               company=self.company, role=self.role, location=self.location, season=self.season,
                               posted_days=self.posted_days, found_after=self.found_after, kind=self.kind,
                               industry=self.industry)


class EmployerIn(BaseModel):
    """A company to watch: a link to one of its job postings or its job board, or just its name."""
    query: str = Field(..., min_length=2, max_length=500)


class EmployerToggle(BaseModel):
    enabled: bool


class ExtApplyIn(BaseModel):
    """The side panel's Apply Selected (ids) and Apply All (all=True: every eligible internship not applied to)."""
    ids: list[str] | None = Field(None, max_length=2000)
    all: bool = False
    preview: bool = False


class CancelIn(BaseModel):
    """Cancel these applications, or (batch=True) everything the current Apply batch has not finished."""
    ids: list[str] | None = Field(None, max_length=2000)
    batch: bool = False


class AutoSubmitIn(BaseModel):
    on: bool


class ImportIn(BaseModel):
    url: str = Field(min_length=8, max_length=2000)


class VerifyIn(BaseModel):
    job_id: str = Field(min_length=1, max_length=200)


class ConfigIn(BaseModel):
    patch: dict[str, dict[str, Any]]
    confirm: str | None = None


class OutreachStartIn(BaseModel):
    companies: list[str] = Field(min_length=1, max_length=20)
    preset_id: int | None = None   # with a preset (and draft unset), the top recruiters are drafted too
    refresh: bool = False          # research again even if recent research exists
    draft: bool | None = None


class DraftManyIn(BaseModel):
    contact_ids: list[int] = Field(min_length=1, max_length=25)
    preset_id: int


class RecruiterIn(BaseModel):
    company: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=3, max_length=120)
    title: str = Field("", max_length=200)
    linkedin_url: str | None = Field(None, max_length=300)
    email: str | None = Field(None, max_length=200)
    preset_id: int | None = None
    draft: bool = True


class DraftIn(BaseModel):
    preset_id: int | None = None
    regenerate: bool = False


class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=2000)
    subject: str | None = Field(None, max_length=200)


class StatusIn(BaseModel):
    status: str


class PresetIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    guidance: str = Field(min_length=10, max_length=2000)
    channel: str = Field(pattern="^(linkedin_note|linkedin_message|email)$")
    is_default: bool = False


class OutreachSettingsIn(BaseModel):
    automatic: bool | None = None
    daily_cap: int | None = None
    per_company: int | None = None
    research_budget: int | None = None


class KeyIn(BaseModel):
    key: str = Field("", max_length=200)


class KBIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    answer: str = Field(min_length=1, max_length=5000)


class SavedAnswerIn(BaseModel):
    key: str | None = Field(None, max_length=1200)   # the entry being edited, when editing
    question: str = Field(min_length=1, max_length=1000)
    answer: str = Field(min_length=1, max_length=5000)
    category: str | None = Field(None, max_length=40)
    company: str = Field("", max_length=200)          # empty: reusable for any employer
    reusable: bool = True
    sensitive: bool | None = None
    enabled: bool = True
    expires_at: str | None = Field(None, max_length=40)


class EnabledIn(BaseModel):
    enabled: bool


class ResumeApplyIn(BaseModel):
    sections: list[str] = Field(max_length=10)


class FactsIn(BaseModel):
    facts: list[dict[str, str]] = Field(max_length=200)


class ConfirmIn(BaseModel):
    confirm: str = Field(max_length=40)


class GmailSecretIn(BaseModel):
    client_secret: str = Field(min_length=8, max_length=200)


TOO_LATE = "Submit was already clicked for this application, so it can't be cancelled."
RESUME_ACTIONS = {"approve", "retry", "not_submitted"}
EMAIL_LABEL = {"needs_attention": "Needs your attention", "interview": "Interview invitation",
               "assessment": "Assessment invitation", "recruiter_response": "Recruiter reply"}
# Apply / Apply Selected: what you picked, unless it is applied, being applied, or waiting on you.
APPLY_PICKED = {s.value for s in (JobStatus.QUEUED_REVIEW, JobStatus.QUEUED_AUTO, JobStatus.SKIPPED,
                                  JobStatus.REJECTED, JobStatus.FAILED, JobStatus.DRY_RUN_OK, JobStatus.NEW)}
# Apply All: eligible jobs not yet applied to. A filled-in dry run counts as unapplied only once submissions are live.
APPLY_ALL = {JobStatus.QUEUED_REVIEW.value, JobStatus.QUEUED_AUTO.value}
# Explore's default view ("All eligible"): everything that passed matching, whatever happened since.
ELIGIBLE = {s.value for s in (JobStatus.QUEUED_REVIEW, JobStatus.QUEUED_AUTO, JobStatus.APPLYING,
                              JobStatus.RETRY_SCHEDULED, JobStatus.DRY_RUN_OK, JobStatus.SUBMITTED,
                              JobStatus.NEEDS_INPUT, JobStatus.NEEDS_HUMAN, JobStatus.NEEDS_LOGIN,
                              JobStatus.SUBMIT_UNCERTAIN, JobStatus.FAILED)}


def create_app(container, poll_s: float = 1.0, logo_fetch=None, outreach_keys=None,  # noqa: ANN001
               outreach_http=None) -> FastAPI:  # noqa: ANN001
    c = container
    db = c.db
    secret = load_secret(c.settings.data_path)
    sampler = MetricsSampler(c)
    red = {"profile": None, "redactor": Redactor()}

    def redactor() -> Redactor:
        if red["profile"] is not c.profile.p:  # rebuilt after a profile edit
            red["profile"] = c.profile.p
            red["redactor"] = Redactor(profile_secrets(c.profile.p))
        return red["redactor"]  # type: ignore[return-value]

    class _LazyRedactor(Redactor):
        def text(self, s):  # noqa: ANN001, ANN202
            return redactor().text(s)

        def value(self, v):  # noqa: ANN001, ANN202
            return redactor().value(v)

    dispatcher = EventDispatcher(db, _LazyRedactor(), metrics=sampler.snapshot, poll_s=poll_s)

    def guarded(fn):  # noqa: ANN001, ANN202 - a management call whose ConfigError becomes its HTTP status
        try:
            return fn()
        except manage.ConfigError as e:
            return JSONResponse({"detail": e.detail}, status_code=e.status)

    async def recruiter_loop():
        while True:
            try:
                await asyncio.to_thread(outreach.discover_submitted)
            except Exception as exc:  # temporary storage or provider failure
                with contextlib.suppress(Exception):
                    db.log(f"Automatic recruiter lookup paused ({type(exc).__name__})", "outreach", "warn")
            if os.getenv("INTERNPILOT_IMPORT_RECEIPTS") == "1":
                try:
                    await asyncio.to_thread(mail.import_receipts)
                except Exception as exc:
                    with contextlib.suppress(Exception):
                        db.log(f"Receipt import paused ({type(exc).__name__})", "mail", "warn")
            await asyncio.sleep(60)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await dispatcher.start()
        # Runs belong to this dashboard process. A restarted cell has no surviving search threads.
        state = outreach.run_state()
        if state.get("active"):
            state.update(active=False, current=None, researching=[])
            db.set_state("outreach_run", json.dumps(state))
        research = asyncio.create_task(recruiter_loop())
        try:
            yield
        finally:
            research.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await research
            await dispatcher.stop()

    app = FastAPI(title="InternPilot", docs_url="/api/docs", openapi_url="/api/openapi.json", lifespan=lifespan)
    app.state.dispatcher = dispatcher
    gateway_secret = os.environ.get("INTERNPILOT_GATEWAY_SECRET") or None
    # Behind the multi-user gateway the gateway signs people in; this process never shows its own sign-in.
    cloud = (CloudAuth(c.settings.data_path, c.settings.public_url)
             if c.settings.public_url and not gateway_secret else None)
    app.state.cloud_auth = cloud
    hosts = set(c.settings.dashboard_allowed_hosts)
    if gateway_secret and c.settings.public_url:
        hosts.add((urlparse(c.settings.public_url).hostname or "").lower())
    app.add_middleware(DashboardGuard, secret=secret, allowed_hosts=hosts,
                       extension_token=load_secret(c.settings.data_path, ".extension_token"), auth=cloud,
                       gateway_secret=gateway_secret)

    def heartbeat() -> float | None:
        hb = db.get_state("agent_heartbeat")
        return float(hb) if hb else None

    def resume_work() -> None:
        """A person unblocked something: have the running agent apply now instead of at its next cycle."""
        db.set_state("apply_now", "1")
        c.supervisor._wake.set()

    def set_status(job_id: str, target: JobStatus, reason: str) -> None:
        try:
            db.set_job_status(job_id, target, actor="user", reason=reason)
        except InvalidTransition as e:
            raise HTTPException(409, str(e)) from e

    # ------------------------------------------------------------ pages
    def spa() -> HTMLResponse:
        index = DIST / "index.html"
        html = index.read_text() if index.exists() else FALLBACK
        resp = HTMLResponse(html, headers={"Cache-Control": "no-store"})
        if cloud is not None or gateway_secret:
            return resp  # on a server the session comes only from signing in
        return set_session_cookie(resp, secret)  # type: ignore[return-value]

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index():
        return spa()

    if cloud is not None:
        _cloud_routes(app, cloud)

    if (DIST / "assets").exists():
        app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/api/health", include_in_schema=False)
    def health():
        return {"ok": True}

    @app.get("/api/session")
    def session():
        return {"ok": True, "mode": c.supervisor.mode, "dry_run": c.settings.application.dry_run,
                "live": c.settings.application.auto_submit and not c.settings.application.dry_run}

    # ------------------------------------------------------------ daily flight report
    @app.get("/api/flight-report")
    def flight_report_view(hours: int = 24):
        from .flight_report import flight_report
        return flight_report(db, hours)

    # ------------------------------------------------------------ overview & legacy summary
    @app.get("/api/overview")
    def overview():
        started = db.get_state("agent_started_at")
        out = queries.overview(db, c.settings, float(started) if started else None, heartbeat())
        out["mode"] = c.supervisor.mode
        out["activity"] = db.get_state("activity", "idle")
        out["discover_pending"] = db.get_state("discover_now") == "1"
        last = db.get_state("last_discovery")
        out["last_discovery"] = float(last) if last else None
        out["budget_usd"] = c.settings.llm.daily_budget_usd
        out["today_usd"] = round(db.cost_today(), 4)
        return out

    @app.get("/api/stats")
    def stats():
        counts = db.job_counts()
        apps = db.list_applications(limit=2000)
        return {
            "jobs": counts,
            "lifecycle": db.lifecycle_counts(),
            "total_jobs": sum(counts.values()),
            "submitted": sum(1 for a in apps if a.status.value == "submitted"),
            "submitted_today": db.submitted_today(),
            "dry_runs": sum(1 for a in apps if a.status.value == "dry_run_ok"),
            "failed": sum(1 for a in apps if a.status.value == "failed"),
            "open_questions": len(db.list_questions("open")),
            "mode": c.supervisor.mode,
            "activity": db.get_state("activity", "idle"),
            "settings": {
                "auto_submit": c.settings.application.auto_submit, "dry_run": c.settings.application.dry_run,
                "max_per_day": c.settings.application.max_per_day,
                "auto_threshold": c.settings.matching.auto_apply_threshold,
                "review_threshold": c.settings.matching.review_threshold,
                "llm": c.settings.llm.provider, "model": c.settings.llm.model,
                "daily_budget_usd": c.settings.llm.daily_budget_usd,
            },
        }

    # ------------------------------------------------------------ explorer
    @app.get("/api/explorer")
    def explorer(q: str | None = Query(None, max_length=200), status: str | None = None,
                 lifecycle_state: str | None = Query(None, alias="lifecycle"), ats: str | None = None,
                 min_score: float | None = None, max_score: float | None = None, sort: str = "score",
                 desc: bool = True, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
                 company: str | None = Query(None, max_length=200), role: str | None = Query(None, max_length=40),
                 location: str | None = Query(None, max_length=200), season: str | None = Query(None, max_length=40),
                 posted_days: int | None = Query(None, ge=1, le=365),
                 found_after: str | None = Query(None, max_length=40),
                 kind: str | None = Query(None, max_length=20), industry: str | None = Query(None, max_length=60)):
        split = lambda v: [x for x in v.split(",") if x] if v else None  # noqa: E731
        f = queries.Filters(q=q, status=split(status), ats=split(ats), min_score=min_score, company=company, role=role,
                            location=location, season=season, posted_days=posted_days, found_after=found_after,
                            kind=kind, industry=industry)
        return queries.jobs_page(db, lifecycle=split(lifecycle_state), max_score=max_score, sort=sort, desc=desc,
                                 offset=offset, limit=limit, f=f, catalog_db=c.settings.discovery.catalog_db)

    # ------------------------------------------------------------ discovery (independent; no Runway needed)
    @app.get("/api/discovery")
    def discovery_status(since: str | None = Query(None, max_length=40)):
        """Is discovery current? Last successful pass, the pass running now (progress), source health, and how many
        eligible internships were first found after `since` (the time of your last visit)."""
        def js(key: str) -> Any:
            try:
                return json.loads(db.get_state(key) or "null")
            except ValueError:
                return None

        last_ok = db.get_state("discovery_last_success")
        out: dict[str, Any] = {
            "interval_minutes": c.settings.discovery.interval_minutes,
            "last_success": float(last_ok) if last_ok else None,
            "last_run": js("discovery_last_run"),
            "progress": js("discovery_progress"),
            "pending": db.get_state("discover_now") == "1",
            "mode": c.supervisor.mode,
            "directory": c.discovery.directory.summary(),
            "community": {"enabled": c.discovery.community is not None,
                          "last_read": float(db.get_state("community_last_read") or 0) or None,
                          "error": db.get_state("community_last_error") or None, "stats": js("community_stats")},
        }
        if since:
            out["new_since"] = len(queries.apply_candidates(db, set(queries.ELIGIBLE), f=queries.Filters(
                status=queries.ELIGIBLE, found_after=since), cap=100000)[0])
        return out

    @app.post("/api/discovery/run")
    def discovery_run():
        """Refresh internships now: every employer board is read (not only the due ones), then new postings are
        scored. Runs in the agent; nothing is applied to."""
        if c.supervisor.mode == "stopped":
            raise HTTPException(409, "The agent is stopped. Resume it to look for internships.")
        db.set_state("discover_now", "1")
        c.supervisor._wake.set()
        return {"ok": True}

    @app.get("/api/employers")
    def employer_list(q: str = Query("", max_length=200), problems: bool = False, offset: int = Query(0, ge=0),
                      limit: int = Query(100, ge=1, le=500)):
        return c.discovery.directory.page(q=q, problems=problems, offset=offset, limit=limit)

    @app.post("/api/employers")
    def employer_add(body: EmployerIn):
        """Watch a company: find its public job board from a link or its name, verify it answers, add it to the
        directory, and read it now."""
        from ..sources import employer_lookup

        try:
            found = employer_lookup.find_board(body.query, c.discovery.wanted)
        except employer_lookup.NotFound as e:
            raise HTTPException(404, str(e)) from e
        added = c.discovery.directory.add(found.board.ats, found.board.token, found.board.name, origin="user")
        rows = c.discovery.directory.page(q=found.board.token)["items"]
        emp = next((r for r in rows if r["ats"] == found.board.ats and r["token"].lower() == found.board.token.lower()),
                   None)
        stats: dict[str, int] = {"new": 0, "boards": 0, "board_errors": 0, "fetched": 0, "expired": 0}
        if emp is not None:
            c.discovery._finish_board(emp, found.result, None, stats,
                                      timedelta(minutes=c.settings.discovery.interval_minutes))
            db.set_state("score_now", "1")
            c.supervisor._wake.set()
        db.log(f"Employer directory: {'added' if added else 'already watching'} {found.board.name or found.board.token}"
               f" ({found.board.ats})", "dashboard")
        return {"added": added, "ats": found.board.ats, "token": found.board.token,
                "name": found.result.company or found.board.name or found.board.token,
                "internships": len(found.result.jobs) + len(found.result.unchanged), "new": stats.get("new", 0)}

    @app.get("/api/companies/browse")
    def companies_browse(q: str = Query("", max_length=200), industry: str = Query("", max_length=60),
                         status: str = Query("", max_length=20), discipline: str = Query("", max_length=40),
                         offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500)):
        """Every known employer with its open internships and how it's monitored (dashboard/companies.py)."""
        from . import companies as companies_mod

        return companies_mod.companies_page(db, c.settings.discovery.catalog_db, q=q, industry=industry,
                                            status=status, discipline=discipline, offset=offset, limit=limit)

    @app.post("/api/employers/{emp_id}")
    def employer_toggle(emp_id: int, body: EmployerToggle):
        if c.discovery.directory.get(emp_id) is None:
            raise HTTPException(404, "No such employer")
        c.discovery.directory.set_enabled(emp_id, body.enabled)
        return {"ok": True}

    @app.get("/api/jobs")
    def jobs(status: str | None = None, company: str | None = None, q: str | None = None,
             min_score: float | None = None, days: int | None = None, order: str = "score DESC",
             limit: int = Query(300, le=1000)):
        since = datetime.now(timezone.utc) - timedelta(days=days) if days else None
        sts = status.split(",") if status else None
        out = []
        for j in db.list_jobs(status=sts, company=company, q=q, min_score=min_score, since=since,
                              order=order, limit=limit):
            d = j.model_dump(mode="json", exclude={"description"})
            d["description_preview"] = j.description[:400]
            out.append(d)
        return out

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        d = queries.job_detail(db, job_id)
        if d is None:
            raise HTTPException(404)
        for t in d["transitions"]:
            t["reason"] = redactor().text(t.get("reason"))
        d["emails"] = mail.for_job(job_id)
        return d

    @app.post("/api/jobs/{job_id}/action")
    def job_action(job_id: str, body: ActionIn):
        j = db.get_job(job_id)
        if not j:
            raise HTTPException(404)
        a = body.action
        if a == "skip" and j.status == JobStatus.APPLYING:
            # A worker is filling this form: changing the status alone would not stop it before Submit.
            if cancel_jobs([job_id], "one", "dashboard: skip")["too_late"]:
                raise HTTPException(409, TOO_LATE)
            return {"ok": True, "status": db.get_job(job_id).status.value}
        target = {"approve": JobStatus.QUEUED_AUTO, "retry": JobStatus.QUEUED_AUTO,
                  "not_submitted": JobStatus.QUEUED_AUTO, "mark_submitted": JobStatus.SUBMITTED,
                  "skip": JobStatus.SKIPPED}.get(a)
        if target is not None:
            if j.status == JobStatus.SUBMIT_UNCERTAIN and a in {"approve", "retry"}:
                raise HTTPException(409, "Submit was clicked for this job; say whether it went through first")
            if a in {"not_submitted", "mark_submitted"} and j.status != JobStatus.SUBMIT_UNCERTAIN:
                raise HTTPException(409, f"{a} only applies to an uncertain submission")
            if not lifecycle.allowed(j.status, target, "user"):
                raise HTTPException(409, f"cannot {a} a job that is {j.status.value}")
            if a in {"not_submitted", "mark_submitted"}:
                db.clear_uncertain(job_id, submitted=a == "mark_submitted")
            set_status(job_id, target, f"dashboard: {a}")
            if a in RESUME_ACTIONS:
                resume_work()
        elif a == "human":
            with c.supervisor._human_lock:
                active = db.get_state("human_session") or db.get_state("human_request")
                if active and _alive():
                    if active == job_id:
                        return {"ok": True, "status": j.status.value}
                    raise HTTPException(409, "Finish the open application window before starting another.")
                if j.status not in {JobStatus.NEEDS_HUMAN, JobStatus.NEEDS_LOGIN, JobStatus.FAILED,
                                    JobStatus.QUEUED_AUTO, JobStatus.QUEUED_REVIEW, JobStatus.DRY_RUN_OK}:
                    raise HTTPException(409, f"a guided session is not available for a job that is {j.status.value}")
                db.set_state("human_request", job_id)
                c.supervisor._wake.set()
        else:
            raise HTTPException(400, "unknown action")
        db.log(f"User action '{a}' on {j.company}", "dashboard", job_id=job_id)
        return {"ok": True, "status": db.get_job(job_id).status.value}

    @app.post("/api/jobs/bulk")
    def bulk_action(body: BulkIn):
        """Approve or skip several review-queue jobs at once. Only queued jobs are touched."""
        target = {"approve": JobStatus.QUEUED_AUTO, "skip": JobStatus.SKIPPED}.get(body.action)
        if target is None:
            raise HTTPException(400, "bulk action must be approve or skip")
        done = 0
        for jid in body.ids[:500]:
            j = db.get_job(jid)
            if j and j.status in {JobStatus.QUEUED_REVIEW, JobStatus.QUEUED_AUTO}:
                set_status(jid, target, f"dashboard bulk: {body.action}")
                done += 1
        db.log(f"User bulk '{body.action}' on {done} jobs", "dashboard", data={"count": done})
        if done and body.action == "approve":
            resume_work()
        return {"ok": True, "changed": done}

    # ------------------------------------------------------------ apply batches
    def is_live() -> bool:
        a = c.settings.application
        return bool(a.auto_submit and not a.dry_run)

    def batch_ids() -> list[str]:
        raw = db.get_state("apply_batch")
        return list(json.loads(raw).get("ids", [])) if raw else []

    def auto_submit_view() -> dict[str, Any]:
        live = is_live()
        return {"auto_submit": live, "blocked": [] if live else manage.live_gate(c, None),
                "forced_dry_run": bool(c.settings.forced.get("dry_run"))}

    @app.get("/api/auto-submit")
    def get_auto_submit():
        return auto_submit_view()

    @app.post("/api/auto-submit")
    def post_auto_submit(body: AutoSubmitIn, source: str = "dashboard"):
        """The Auto Submit switch. On: an Apply click authorizes that batch to be submitted, without a prompt
        per application. Off: dry run, and unused authorizations are withdrawn."""
        try:
            manage.set_auto_submit(c, body.on)
        except manage.ConfigError as e:
            return JSONResponse({"detail": e.detail}, status_code=e.status)
        db.log(f"Auto Submit turned {'on' if body.on else 'off'} from the {source}", "dashboard",
               "warn" if body.on else "info")
        return auto_submit_view()

    @app.post("/api/apply")
    def apply(body: ApplyIn, source: str = "dashboard"):
        """Queue applications. Jobs go to the same auto-apply queue as the agent's own picks, through the same
        lifecycle rules (daily limits, the duplicate check, the submit-intent log). With Auto Submit on, the click
        also authorizes exactly these jobs to be submitted, recorded with the batch; nothing else ever is."""
        live = is_live()
        if body.ids is not None:
            allowed = APPLY_PICKED
            ids, rest = queries.apply_candidates(db, allowed, ids=body.ids[:2000])
        else:
            allowed = APPLY_ALL | ({JobStatus.DRY_RUN_OK.value} if live else set())
            # One the person cancelled by itself is not swept up again here; its own Apply button brings it back.
            ids, rest = queries.apply_candidates(db, allowed, f=body.filters(), skip=db.cancelled_ids("one"))
        already = sum(1 for i in ids if (j := db.get_job(i)) and j.status == JobStatus.QUEUED_AUTO)
        out = {"count": len(ids), "already_queued": already, "excluded": rest, "live": live, "auto_submit": live,
               "mode": c.supervisor.mode, "agent_alive": _alive()}
        # What the profile still lacks: shown before a batch starts, so it is answered once in My Profile instead
        # of on every application. Without a resume, name or email no application can be filled at all.
        from .. import completeness

        chk = completeness.check(c.profile.p, Path(c.settings.application.resume_path).exists())
        out["profile_missing"] = [{"id": i["id"], "label": i["label"], "section": i["section"]}
                                  for i in chk["missing_required"]]
        essential = {"resume", "name", "email"} & {i["id"] for i in chk["missing_required"]}
        if body.preview:
            return out
        if essential and ids:
            return JSONResponse({"detail": "Finish your profile first: add your resume, name and email in My Profile.",
                                 "profile_missing": out["profile_missing"]}, status_code=409)
        batch_id = uuid.uuid4().hex[:12]
        if live and ids:
            # Before the jobs are queued, so a worker that picks one up already sees its authorization.
            db.authorize(ids, batch_id, source)
            db.log(f"Auto Submit: authorized {len(ids)} application(s) in batch {batch_id}", "dashboard", "warn",
                   data={"batch_id": batch_id, "count": len(ids)})
        out["batch_id"] = batch_id if ids else None
        for jid in ids:
            j = db.get_job(jid)
            if j and j.status != JobStatus.QUEUED_AUTO:
                set_status(jid, JobStatus.QUEUED_AUTO, "dashboard: apply")
        raw = db.get_state("apply_batch")
        prev_rec = json.loads(raw) if raw else {}
        prev = list(prev_rec.get("ids", []))
        prog = queries.batch_progress(db, prev)
        keep = prev if prog["active"] else []  # a finished batch is replaced; a running one grows
        merged = keep + [i for i in ids if i not in set(keep)]
        authorized = (list(prev_rec.get("authorized", [])) if keep else []) + (ids if live else [])
        db.set_state("apply_batch", json.dumps({
            "ids": merged, "started": prev_rec.get("started") if keep else datetime.now(timezone.utc).isoformat(),
            "batches": (prev_rec.get("batches", []) if keep else []) + ([batch_id] if ids else []),
            "authorized": list(dict.fromkeys(authorized))}))
        db.log(f"User queued {len(ids)} application(s)", "dashboard", data={"count": len(ids)})
        if ids:
            resume_work()
        return out

    def cancel_jobs(ids: list[str], how: str, source: str) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {"cancelled": [], "stopping": [], "too_late": [], "not_active": []}
        for jid in dict.fromkeys(ids):
            out[db.cancel_application(jid, how)].append(jid)
        n = len(out["cancelled"]) + len(out["stopping"])
        if n or out["too_late"]:
            db.log(f"User cancelled {n} application(s)" + (f"; {len(out['too_late'])} already clicked Submit"
                                                           if out["too_late"] else ""), "dashboard",
                   job_id=ids[0] if len(ids) == 1 else None, data={"count": n, "source": source})
        return out

    @app.post("/api/apply/cancel")
    def cancel_apply(body: CancelIn, source: str = "dashboard"):
        """Cancel applications before they are submitted (decision 084). A queued one stops at once; one being filled
        stops at its next check, and from the moment this returns its Submit can no longer be clicked. One whose
        Submit was already clicked is reported as `too_late` and left alone."""
        if body.batch == (body.ids is not None):
            raise HTTPException(400, "send ids or batch, not both")
        ids = batch_ids() if body.batch else body.ids or []
        return cancel_jobs(ids, "all" if body.batch else "one", source)

    @app.get("/api/batch")
    def batch():
        raw = db.get_state("apply_batch")
        out = queries.batch_progress(db, batch_ids())
        rec = json.loads(raw) if raw else {}
        out.update(live=is_live(), auto_submit=is_live(), mode=c.supervisor.mode, agent_alive=_alive(),
                   started=rec.get("started"), authorized=len(rec.get("authorized", [])))
        return out

    def _alive() -> bool:
        hb = heartbeat()
        return hb is not None and time.time() - hb < 45

    # ------------------------------------------------------------ pipeline & applications
    @app.get("/api/pipeline")
    def pipeline():
        return queries.pipeline(db)

    @app.get("/api/applications")
    def applications(limit: int = Query(300, le=1000)):
        out = []
        for a in db.list_applications(limit=limit):
            d = a.model_dump(mode="json")
            j = db.get_job(a.job_id)
            d["company"], d["title"] = (j.company, j.title) if j else ("?", "?")
            d["score"] = j.score if j else None
            out.append(d)
        return out

    @app.post("/api/applications/drafts")
    def display_drafts(body: DraftDisplayIn):
        # Only a per-account board preference. Never mutate job status, evidence or permissions.
        ids: list[int] = []
        if body.snapshot is not None:
            ids, snapshot = queries.draft_snapshot(db)
            if body.snapshot != snapshot:
                raise HTTPException(409, "The draft list changed. Refresh and try again.")
        db.set_state(queries.CLEARED_DRAFTS, json.dumps(ids))
        return {"ok": True}

    @app.get("/api/applications/page")
    def applications_page(status: str | None = None, job_status: str | None = None, offset: int = Query(0, ge=0),
                          limit: int = Query(50, ge=1, le=200), board: Literal["active", "cleared", ""] = ""):
        out = queries.applications_page(db, status.split(",") if status else None, offset, limit,
                                        job_status.split(",") if job_status else None, board)
        for r in out["items"]:
            r["error"] = redactor().text(r.get("error"))
        latest = mail.latest_by_job(list({r["job_id"] for r in out["items"] if r.get("job_id")}))
        for r in out["items"]:
            r["email"] = latest.get(r["job_id"])
        return out

    @app.get("/api/applications/{app_id}")
    def application(app_id: int):
        d = queries.application_detail(db, app_id)
        if d is None:
            raise HTTPException(404)
        d["emails"] = mail.for_job(d["job"]["id"]) if d.get("job") else []
        return d

    # ------------------------------------------------------------ human action center
    def attention_view() -> dict[str, Any]:
        """Needs Attention: the applications waiting on you, plus employer emails that ask something of you."""
        from ..agents.evidence import project_response
        from ..agents.responses import NO_AI_POLICY

        out = queries.attention(db, asks=c.settings.application.autonomy == "ask")
        for group in out["questions"]:
            job = db.get_job(group["job_id"])
            if not job or NO_AI_POLICY.search(job.description or ""):
                continue
            for q in group["questions"]:
                if q["field_type"] == "textarea" and q["reason"] == "unknown" and not q["options"]:
                    suggestion = project_response(c.profile, q["question"], job=job, preview=True)
                    if suggestion:
                        q["suggestion"] = suggestion
        found = mail.attention()
        # A job paused on an emailed code points at the email that carries it; that code is shown there, once.
        paused = {j["id"] for j in out["verification"]}
        codes: dict[str, dict[str, Any]] = {}
        for e in found:
            if e["code"] and e["job_id"] in paused and e["job_id"] not in codes:
                codes[e["job_id"]] = e
        for j in out["verification"]:
            j["code_email"] = codes.get(j["id"])
        out["emails"] = [e for e in found if not (e["code"] and e["job_id"] in paused)]
        out["counts"]["emails"] = len(out["emails"])
        out["counts"]["items"] += len(out["emails"])
        return out

    @app.get("/api/attention")
    def attention():
        return attention_view()

    # Recovery of stale records (internpilot/agents/recovery_review.py): the plan is read-only; running it re-checks
    # jobs as dry runs only (authorizations withdrawn first) and closes questions that can't be acted on.
    @app.get("/api/recovery")
    def recovery_plan():
        from ..agents.recovery_review import plan

        steps = [s.view() for s in plan(c)]
        doable = [s for s in steps if s["action"] in {"recheck_dry_run", "resolve_from_profile",
                                                       "dismiss_stale_questions"}]
        return {"steps": steps, "actionable": len(doable),
                "rechecks": sum(s["action"] == "recheck_dry_run" for s in steps)}

    @app.post("/api/recovery")
    def recovery_run():
        from ..agents.recovery_review import execute, plan

        steps = [s for s in plan(c) if s.action != "person"]
        done = execute(c, steps)
        if done.get("recheck_dry_run"):
            resume_work()
        db.log(f"Recovery run from the dashboard: {done}", "dashboard")
        return {"ok": True, "done": done}

    @app.get("/api/questions")
    def questions():
        out = []
        for q in db.list_questions("open"):
            d = q.model_dump(mode="json")
            j = db.get_job(q.job_id)
            d["company"] = j.company if j else "?"
            out.append(d)
        return out

    @app.post("/api/questions/{qid}")
    def answer(qid: int, body: AnswerIn):
        text = body.answer.strip()
        if not text:
            raise HTTPException(400, "empty answer")
        orig = next((q for q in db.list_questions("open") if q.id == qid), None)
        if orig is None:
            raise HTTPException(409, "This question has already been handled. Refresh the list.")
        else:
            # Stored with the scope its category allows, then reused for every equivalent open question
            # (same meaning, any wording) so you are asked once.
            j0 = db.get_job(orig.job_id)
            touched = set(c.application.resolver.remember(qid, text, j0.company if j0 else "", orig.question,
                                                          orig.field_type, orig.options))
        c.profile.invalidate_kb()
        resumed = []
        # Every job whose last open question this answered goes straight back into the queue.
        for jid in touched:
            j = db.get_job(jid)
            if j and j.status == JobStatus.NEEDS_INPUT and db.open_question_count(jid) == 0:
                set_status(jid, JobStatus.QUEUED_AUTO, "all questions answered")
                resumed.append(jid)
        if resumed:
            db.log(f"Answers complete; resuming {len(resumed)} application(s)", "dashboard")
            resume_work()
        return {"ok": True, "resumed": resumed}

    @app.get("/api/kb")
    def kb():
        return db.kb_all()

    @app.get("/api/questionnaire")
    def questionnaire():
        """Every open question across paused applications, merged so each is asked once."""
        return queries.questionnaire(db, c.application.resolver)

    @app.get("/api/metrics/autonomy")
    def autonomy(since: str | None = None):
        return queries.autonomy(db, since)

    @app.put("/api/kb")
    def kb_put(body: KBIn):
        manage.save_answer(c, {"question": body.question, "answer": body.answer})
        return {"ok": True}

    @app.delete("/api/kb/{qkey:path}")
    def kb_delete(qkey: str):
        n = db.kb_delete(qkey)
        c.profile.invalidate_kb()
        return {"ok": True, "deleted": n}

    # Saved Answers: the library every application draws on.
    @app.get("/api/answers")
    def answers_list():
        return manage.saved_answers(c)

    @app.put("/api/answers")
    def answers_put(body: SavedAnswerIn):
        return guarded(lambda: manage.save_answer(c, body.model_dump()))

    @app.post("/api/answers/enabled")
    def answers_enabled(key: str = Query(..., max_length=1200), body: EnabledIn = ...):  # type: ignore[assignment]
        return guarded(lambda: manage.set_answer_enabled(c, key, body.enabled))

    @app.delete("/api/answers")
    def answers_delete(key: str = Query(..., max_length=1200)):
        n = db.kb_delete(key)
        if not n:
            raise HTTPException(404)
        c.profile.invalidate_kb()
        return {"ok": True, "answers": manage.saved_answers(c)}

    # ------------------------------------------------------------ monitoring & analytics
    @app.get("/api/events")
    def events(after_id: int = 0, limit: int = Query(150, le=1000)):
        r = redactor()
        return [{**e, "message": r.text(e["message"]), "data": e["data"] and r.text(e["data"])}
                for e in db.events(after_id, limit)]

    @app.get("/api/monitor")
    def monitor():
        m = sampler.snapshot(len(dispatcher.subs)).model_dump()
        m["recent_errors"] = queries.recent_errors(db, redactor())
        m["retries"] = queries.retries(db)
        m["config"] = {"workers": c.settings.application.workers,
                       "per_domain_concurrency": c.settings.application.per_domain_concurrency,
                       "min_seconds_between": c.settings.application.min_seconds_between}
        m["stream"] = {**dispatcher.stats, "clients": len(dispatcher.subs), "cursor": "{}.{}".format(*dispatcher.cursor)}
        return m

    cache: dict[str, Any] = {"key": None, "at": 0.0, "value": None}

    @app.get("/api/analytics")
    def analytics():
        key = db.event_cursor()
        if cache["key"] != key or time.time() - cache["at"] > 60:
            cache.update(key=key, at=time.time(), value=queries.analytics(db, db.usage_summary()))
        return cache["value"]

    @app.get("/api/standing-answers")
    def standing_answers():
        from ..agents import standing

        worked = [e.company for e in c.profile.p.experience]
        return {"rules": standing.load(db), "asked": standing.impact(db, worked)}

    @app.put("/api/standing-answers")
    def save_standing_answers(body: dict[str, Any] = Body(...)):  # noqa: B008
        """Answers for every employer (decision 080): the person's own rules, each off until they turn it on."""
        from ..agents import standing

        worked = [e.company for e in c.profile.p.experience]
        rules = standing.save(db, body)
        closed = standing.answer_waiting(db, worked)
        db.log("Answers for every employer: " + (", ".join(k for k, v in rules.items() if v.get("on")) or "all off")
               + (f"; answered {closed} waiting question(s)" if closed else ""), "dashboard")
        return {"rules": rules, "asked": standing.impact(db, worked), "answered": closed}

    @app.get("/api/outcomes")
    def outcomes_report():
        from .outcomes import funnel

        return funnel(db)

    @app.get("/api/usage")
    def usage():
        u = db.usage_summary()
        u["budget_usd"] = c.settings.llm.daily_budget_usd
        return u

    # ------------------------------------------------------------ live stream
    @app.get("/api/stream")
    async def stream(request: Request, last_event_id: str | None = Query(None, alias="lastEventId")):
        sub, replay, hello = await dispatcher.subscribe(request.headers.get("last-event-id") or last_event_id)

        async def gen():
            views = c.application.remote_views if request.query_params.get("verification") == "1" else None
            if views:
                views.dashboard(True)
            previous = object()
            try:
                yield "retry: 3000\n\n"
                yield sse(hello)
                for f in replay:
                    yield f
                while True:
                    try:
                        # Current tab only. Never replay a stale prompt from the event history.
                        if views and (prompt := views.prompt()) != previous:
                            previous = prompt
                            yield f"event: verification\ndata: {json.dumps(prompt)}\n\n"
                        frame = await asyncio.wait_for(sub.queue.get(), timeout=15)
                    except TimeoutError:
                        if await request.is_disconnected():
                            return
                        yield ": keep-alive\n\n"
                        continue
                    if frame is None:  # cut off (too slow) or server stopping: the client reconnects
                        return
                    yield frame
            finally:
                if views:
                    views.dashboard(False)
                dispatcher.unsubscribe(sub)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------ configuration & controls
    @app.get("/api/config")
    def get_config():
        return manage.config_view(c)

    @app.put("/api/config")
    def put_config(body: ConfigIn):
        try:
            return manage.update_config(c, body.patch, body.confirm)
        except manage.ConfigError as e:
            return JSONResponse({"detail": e.detail}, status_code=e.status)

    @app.post("/api/control")
    def control(body: ActionIn):
        a = body.action
        if a in {"start", "resume"}:
            c.supervisor.set_mode("running")
        elif a == "pause":
            c.supervisor.set_mode("paused")
        elif a == "stop":
            c.supervisor.set_mode("stopped")
        elif a == "emergency_stop":
            c.supervisor.emergency_stop("pressed in the dashboard")
        elif a == "run_now":
            db.set_state("run_now", "1")
            c.supervisor._wake.set()
        elif a == "discover":
            db.set_state("discover_now", "1")
            c.supervisor._wake.set()
            db.log("Discovery requested", "dashboard")
        else:
            raise HTTPException(400, "unknown action")
        return {"mode": c.supervisor.mode}

    # ------------------------------------------------------------ Chrome extension
    @app.get("/api/summary")
    def summary():
        """Everything the toolbar popup, badge and notifications need, in one small request."""
        att = attention_view()
        items = []
        for kind in ("verification", "authentication", "uncertain", *(("failed",) if att["asks"] else ())):
            for j in att[kind]:
                la = j.get("last_application") or {}
                items.append({"job_id": j["id"], "kind": kind, "company": j["company"], "title": j["title"],
                              "detail": (redactor().text(la.get("error") or "") or "")[:160]})
        for g in att["questions"] if att["asks"] else ():
            items.append({"job_id": g["job_id"], "kind": "questions", "company": g["company"], "title": g["title"],
                          "detail": f"{len(g['questions'])} question(s) to answer"})
        for e in att["emails"]:  # employer emails that ask something of you (codes are never sent to the extension)
            items.append({"job_id": e["job_id"] or "", "kind": "email", "email_id": e["id"],
                          "company": e["company"] or e["sender_name"] or "", "title": e["title"] or "",
                          "detail": (EMAIL_LABEL.get(e["kind"], "Email") + ": " + (e["subject"] or ""))[:160]})
        last = db.get_state("last_discovery")
        prog = queries.batch_progress(db, batch_ids())
        raw = db.get_state("apply_batch")
        return {
            "agent_alive": _alive(), "mode": c.supervisor.mode, "activity": db.get_state("activity", "idle"),
            "live": is_live(), "dry_run": c.settings.application.dry_run, **auto_submit_view(),
            "available": db.job_counts().get(JobStatus.QUEUED_REVIEW.value, 0),
            "attention": {"count": att["counts"]["items"], "items": items[:50]},
            "batch": {**prog, "started": json.loads(raw).get("started") if raw else None},
            "last_discovery": float(last) if last else None,
            "dashboard": f"http://{c.settings.dashboard_host}:{c.settings.dashboard_port}",
        }

    @app.post("/api/ext/control")
    def ext_control(body: ActionIn):
        """The popup's buttons. Deliberately narrower than /api/control: no emergency stop, no settings."""
        if body.action not in {"pause", "resume", "discover"}:
            raise HTTPException(400, "unknown action")
        out = control(body)
        db.log(f"{body.action.capitalize()} from the Chrome extension", "dashboard")
        return out

    # ------------------------------------------------------------ company logos
    logos = LogoStore(c.settings.data_path / "logos", fetch=logo_fetch)
    warming = threading.Lock()

    def companies() -> dict[str, list[dict[str, Any]]]:
        # Every employer a page can show (Explore with any filter, Applications, Outreach, details): employers of
        # postings you can act on first, so their logos are looked up first, then the rest. Duplicates add nothing.
        from sqlalchemy import func, select

        from ..schema import jobs, outreach_contacts

        by: dict[str, list[dict[str, Any]]] = {}
        rows = db._all(select(jobs.c.company, jobs.c.apply_url, jobs.c.url, jobs.c.status,
                              func.substr(jobs.c.description, 1, 2000).label("description"))
                       .where(jobs.c.status != JobStatus.DUPLICATE.value))
        first = set(queries.ELIGIBLE) | {JobStatus.NEW.value}
        for r in sorted(rows, key=lambda r: r["status"] not in first):
            lst = by.setdefault(r["company"], [])
            if len(lst) < 5:
                lst.append({"apply_url": r["apply_url"] or "", "url": r["url"] or "",
                            "description": r["description"] or ""})
        for r in db._all(select(outreach_contacts.c.company).distinct()):
            by.setdefault(r["company"], [])
        return by

    def warm(by: dict[str, list[dict[str, Any]]]) -> None:
        if not warming.acquire(blocking=False):
            return  # a warm-up is already running
        try:
            logos.warm(by)
            # Employers' own names found on their job pages replace board slugs ("palantir").
            if getattr(c, "discovery", None) is not None and hasattr(c.discovery, "adopt_names"):
                c.discovery.adopt_names(logos.names())
        except Exception as e:  # noqa: BLE001 - logos are cosmetic; never take the dashboard down
            db.log(f"Logo fetch error: {type(e).__name__}", "dashboard", "warn")
        finally:
            warming.release()

    @app.get("/api/logos")
    def logo_index():
        """Each company's logo (when its employer publishes one) and display name. Companies not looked up yet
        are fetched in the background; `pending` says how many, so the page can ask again."""
        by = companies()
        pending = logos.pending(by)
        if pending:
            threading.Thread(target=warm, args=(by,), name="logo-warm", daemon=True).start()
        out = {}
        for name in by:
            info = logos.cached(name)
            ok = bool(info and logos.path(info))
            out[name] = {"key": company_key(name), "name": display_name(name, info),
                         "logo": f"/api/logos/{info.key}.png?v={int(info.fetched)}" if ok and info else None,
                         "tile": info.tile if ok and info else None}
        return {"companies": out, "pending": len(pending)}

    @app.get("/api/logos/{key}.png")
    def logo_file(key: str):
        info = logos.index.get(key)
        p = logos.path(info) if info else None
        if p is None:
            raise HTTPException(404)
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=604800"})

    # ------------------------------------------------------------ Chrome side panel
    @app.get("/api/ext/jobs")
    def ext_jobs(q: str | None = Query(None, max_length=200), view: str = "open",
                 limit: int = Query(200, ge=1, le=200)):
        """Internships for the side panel: `open` = not applied yet (what Apply All takes), `eligible` = every
        eligible one, including those filled, submitted or waiting on you."""
        sts = {"open": sorted(APPLY_ALL | ({JobStatus.DRY_RUN_OK.value} if is_live() else set())),
               "eligible": sorted(ELIGIBLE)}.get(view)
        if sts is None:
            raise HTTPException(400, "view must be open or eligible")
        page = queries.jobs_page(db, q=q, status=sts, sort="score", desc=True, limit=limit)
        keep = ("id", "company", "title", "location", "score", "status", "ats", "posted_at", "priority", "cancelling")
        return {"total": page["total"], "items": [{k: r.get(k) for k in keep} for r in page["items"]],
                "live": is_live(), "mode": c.supervisor.mode, "agent_alive": _alive()}

    @app.post("/api/ext/apply")
    def ext_apply(body: ExtApplyIn):
        """Same rules as the dashboard's Apply (dry run, live gate, limits, duplicate check): nothing new here."""
        if body.all == (body.ids is not None):
            raise HTTPException(400, "send ids or all, not both")
        out = apply(ApplyIn.model_validate({"ids": body.ids, "preview": body.preview}),
                    source="side panel")
        if not body.preview:
            db.log(f"Apply from the Chrome side panel ({out['count']})", "dashboard", data={"count": out["count"]})
        return out

    @app.post("/api/ext/apply/cancel")
    def ext_cancel(body: CancelIn):
        """The side panel's Cancel: the same as the dashboard's."""
        return cancel_apply(body, source="side panel")

    @app.post("/api/ext/auto-submit")
    def ext_auto_submit(body: AutoSubmitIn):
        """The side panel's Auto Submit switch: the same switch as the dashboard's."""
        return post_auto_submit(body, source="side panel")

    GUIDED = {JobStatus.NEEDS_HUMAN, JobStatus.NEEDS_LOGIN}

    # ------------------------------------------------------------ connected accounts (Settings -> Accounts)
    @app.get("/api/accounts")
    def accounts():
        """What each connection is, whether it works, and how it is made. Nothing secret is returned."""
        from ..secrets import key_source

        cloud = app.state.cloud_auth
        m = mail.status()
        src = key_source()
        return {
            "sign_in": {"cloud": cloud is not None, "sessions": len(cloud.sessions()) if cloud else None,
                        "url": cloud.public_url if cloud else None},
            "ai": {"connected": src != "none", "source": src, "model": c.settings.llm.model,
                   "fast_model": c.settings.llm.fast_model, "daily_budget_usd": c.settings.llm.daily_budget_usd},
            "email": {"connected": bool(m.get("connected")), "provider": m.get("provider"), "label": m.get("label"),
                      "account": m.get("account"), "last_sync": m.get("last_sync"), "last_error": m.get("last_error"),
                      "configured": bool(m.get("configured"))},
            # LinkedIn offers individuals no API for finding people or sending messages. Recruiters are found
            # with web search and checked; their profile links open in your own signed-in browser.
            "linkedin": {"connected": False, "method": "profile_links"},
            # Runway has no public API and its terms forbid automated access, so it is never scraped.
            "runway": {"connected": False, "enabled": bool(c.settings.discovery.runway.enabled),
                       "method": "manual_import"},
        }

    # ------------------------------------------------------------ the assist browser, inside the website
    @app.get("/api/remote")
    def remote_sessions():
        views = c.application.remote_views
        return {"active": views.active() if views else [], "session": db.get_state("human_session") or None}

    @app.websocket("/api/remote/{job_id}/ws")
    async def remote_ws(ws: WebSocket, job_id: str):
        """Frames of the assist tab out (JSON header, then the JPEG), your input in. The guard has already
        checked the signed-in session and that the page is this site's own."""
        views = c.application.remote_views
        await ws.accept()
        session = None
        for i in range(180):  # Open browser was just pressed: the agent starts the session within seconds
            session = views.get(job_id) if views else None
            if session is not None or db.get_job(job_id) is None:
                break
            if i >= 6 and job_id not in (db.get_state("human_session"), db.get_state("human_request")):
                break  # A stale link has no browser to attach to.
            if i % 10 == 0:
                await ws.send_json({"type": "status", "state": "starting"})
            await asyncio.sleep(0.5)
        if session is None:
            await ws.send_json({"type": "status", "state": "unavailable"})
            await ws.close()
            return
        queue = session.subscribe()

        async def frames() -> None:
            while True:
                f = await queue.get()
                if f is None:
                    j = db.get_job(job_id)
                    await ws.send_json({"type": "status", "state": "ended",
                                        "status": j.status.value if j else None})
                    return
                await ws.send_json({"type": "frame", "w": f.width, "h": f.height, "url": session.url[:300]})
                await ws.send_bytes(f.jpeg)

        async def inputs() -> None:
            while True:
                msg = await ws.receive_json()
                if isinstance(msg, dict):
                    try:
                        await session.act(msg)
                    except Exception as e:  # noqa: BLE001 - a click on a page mid-navigation: say so, carry on
                        await ws.send_json({"type": "status", "state": "input_error", "detail": type(e).__name__})

        tasks = [asyncio.create_task(frames()), asyncio.create_task(inputs())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            session.unsubscribe(queue)
            with contextlib.suppress(Exception):
                await ws.close()

    @app.get("/api/ext/attention")
    def ext_attention():
        """Applications only you can move on: a human-verification step (CAPTCHA, emailed code) or a sign-in. Each
        was filled as far as it could go and the batch moved on; Verify opens it in InternPilot's browser window,
        you complete the check, and the agent submits and records the confirmation."""
        rows = db.list_jobs(status=[s.value for s in GUIDED], limit=100)
        latest = db.latest_applications([j.id for j in rows]) if rows else {}
        codes = {e["job_id"]: e for e in mail.attention() if e.get("code") and e.get("job_id")}
        items = []
        for j in sorted(rows, key=lambda j: -(j.score or 0)):
            a = latest.get(j.id)
            ch = (a.evidence or {}).get("challenge") if a else None
            code = codes.get(j.id)
            items.append({"job_id": j.id, "company": j.company, "title": j.title,
                          "kind": "sign_in" if j.status == JobStatus.NEEDS_LOGIN else "verification",
                          "challenge": (ch or {}).get("kind"), "stage": (ch or {}).get("stage"),
                          "filled": len(a.answers or {}) if a else 0,
                          "detail": (redactor().text((a.error if a else "") or "") or "")[:300],
                          "code": code.get("code") if code else None})
        last = db.get_state("human_session_last")
        return {"items": items, "session": db.get_state("human_session") or None, "agent_alive": _alive(),
                "live": is_live(), "last": json.loads(last) if last else None}

    @app.post("/api/ext/verify")
    def ext_verify(body: VerifyIn):
        """Open the guided session for one paused application (the same as Open browser in Needs Attention)."""
        j = db.get_job(body.job_id)
        if j is None:
            raise HTTPException(404, "No such application")
        if j.status not in GUIDED:
            raise HTTPException(409, f"Nothing to verify: it is {j.status.value.replace('_', ' ')}")
        if not _alive():
            raise HTTPException(503, "The agent isn't running, so it can't open the window. Start it, then try again")
        with c.supervisor._human_lock:
            busy = db.get_state("human_session") or db.get_state("human_request")
            if busy == j.id:
                return {"ok": True, "job_id": j.id}
            if busy:
                raise HTTPException(409, "Another verification window is open; finish that one first")
            if is_live() and db.authorization(j.id) is None:
                # Pressing Verify on this one application, with Auto Submit on, is the Apply click for it.
                db.authorize([j.id], f"verify-{int(time.time())}", "side panel verify")
            db.set_state("human_request", j.id)
            c.supervisor._wake.set()
        db.log(f"Verify from the Chrome side panel: {j.company}", "dashboard", job_id=j.id)
        return {"ok": True, "job_id": j.id}

    @app.post("/api/import")
    @app.post("/api/ext/import")
    def ext_import(body: ImportIn):
        """Add the employer posting open in the active tab (reached, for example, from a job site's Apply link)
        and score it. Nothing is applied to: it shows up in Explore like any discovered posting."""
        from . import imports

        try:
            found = imports.fetch_posting(body.url)
        except imports.ImportError_ as e:
            raise HTTPException(422, str(e)) from e
        existing = db.get_job(found.id) or db.find_duplicate(found)
        if existing is None:
            job = imports.as_import(found)
            c.discovery.ingest(job)
            j = db.get_job(job.id)
            if j is not None and j.status == JobStatus.NEW:
                c.matching.apply_result(j, c.matching.score(j))
            existing = db.get_job(job.id)
            db.log(f"Added from its link: {found.company}", "dashboard", job_id=job.id)
            added = True
        else:
            added = False
        assert existing is not None
        return {"added": added, "job": {"id": existing.id, "company": existing.company, "title": existing.title,
                                        "status": existing.status.value, "score": existing.score}}

    # ------------------------------------------------------------ outreach (the user sends every message)
    from ..outreach import KEYS as OUTREACH_KEYS
    from ..outreach import Outreach, OutreachError, store_key

    outreach = Outreach(db, c.profile, c.llm, keys=outreach_keys, http=outreach_http)
    app.state.outreach = outreach

    def oe(fn, *a, **kw):  # noqa: ANN001, ANN002, ANN003, ANN202
        try:
            return fn(*a, **kw)
        except OutreachError as e:
            return JSONResponse({"detail": e.detail}, status_code=e.status)

    @app.get("/api/outreach")
    def outreach_view():
        return outreach.view()

    @app.get("/api/outreach/companies")
    def outreach_companies():
        return outreach.companies()

    @app.post("/api/outreach/start")
    def outreach_start(body: OutreachStartIn):
        """Research and verify recruiters at these companies in the background (any company name, not only ones
        in your history). Drafting is a separate step unless a preset is given."""
        return oe(outreach.start, body.companies, body.preset_id, False, body.refresh, body.draft)

    @app.post("/api/outreach/draft")
    def outreach_draft_many(body: DraftManyIn):
        """One message for each recruiter you picked, written with the preset you chose."""
        return oe(outreach.draft_many, body.contact_ids, body.preset_id)

    @app.get("/api/outreach/run")
    def outreach_run():
        return outreach.run_state()

    @app.post("/api/outreach/recruiters")
    def outreach_add(body: RecruiterIn):
        """A recruiter you found yourself (a LinkedIn profile link, name and title): ranked, optionally drafted."""
        def go():  # noqa: ANN202
            cid = outreach.add(body.company, body.name, body.title, body.linkedin_url, body.email)
            return outreach.draft(cid, body.preset_id) if body.draft else {"id": cid}
        return oe(go)

    @app.post("/api/outreach/recruiters/{cid}/dismiss")
    def outreach_dismiss(cid: int):
        outreach.store.dismiss(cid)
        return {"ok": True}

    @app.post("/api/outreach/recruiters/{cid}/draft")
    def outreach_draft(cid: int, body: DraftIn):
        return oe(outreach.draft, cid, body.preset_id, body.regenerate)

    @app.put("/api/outreach/messages/{mid}")
    def outreach_edit(mid: int, body: MessageIn):
        return oe(outreach.edit, mid, body.body, body.subject)

    @app.post("/api/outreach/messages/{mid}/open")
    def outreach_open(mid: int):
        """The text to copy and the page to send it from (profile, people search or a pre-filled email)."""
        return oe(outreach.open, mid)

    @app.post("/api/outreach/messages/{mid}/status")
    def outreach_status(mid: int, body: StatusIn):
        return oe(outreach.mark, mid, body.status)

    @app.get("/api/outreach/history")
    def outreach_history():
        return outreach.store.history()

    # The Chrome side panel's Outreach section: the same actions under /api/ext/outreach, the only Outreach paths the
    # extension token opens (no presets editing, no keys, no settings).
    @app.get("/api/ext/outreach")
    def ext_outreach_view():
        v = outreach.view()
        v["settings"] = {k: v["settings"][k] for k in ("daily_cap", "per_company", "research")}
        return v

    @app.get("/api/ext/outreach/companies")
    def ext_outreach_companies():
        return outreach.companies()

    @app.post("/api/ext/outreach/find")
    def ext_outreach_find(body: OutreachStartIn):
        return oe(outreach.start, body.companies, None, False, body.refresh, False)

    @app.post("/api/ext/outreach/draft")
    def ext_outreach_draft(body: DraftManyIn):
        return oe(outreach.draft_many, body.contact_ids, body.preset_id)

    @app.get("/api/ext/outreach/history")
    def ext_outreach_history():
        return outreach.store.history()

    @app.post("/api/ext/outreach/messages/{mid}/open")
    def ext_outreach_open(mid: int):
        return oe(outreach.open, mid)

    @app.put("/api/ext/outreach/messages/{mid}")
    def ext_outreach_edit(mid: int, body: MessageIn):
        return oe(outreach.edit, mid, body.body, body.subject)

    @app.post("/api/ext/outreach/messages/{mid}/status")
    def ext_outreach_status(mid: int, body: StatusIn):
        return oe(outreach.mark, mid, body.status)

    @app.post("/api/ext/outreach/recruiters/{cid}/dismiss")
    def ext_outreach_dismiss(cid: int):
        outreach.store.dismiss(cid)
        return {"ok": True}

    @app.post("/api/outreach/presets")
    def outreach_preset_new(body: PresetIn):
        return outreach.store.save_preset(None, body.name, body.guidance, body.channel, body.is_default)

    @app.put("/api/outreach/presets/{pid}")
    def outreach_preset_put(pid: int, body: PresetIn):
        if outreach.store.preset(pid) is None:
            raise HTTPException(404)
        return outreach.store.save_preset(pid, body.name, body.guidance, body.channel, body.is_default)

    @app.delete("/api/outreach/presets/{pid}")
    def outreach_preset_delete(pid: int):
        if len(outreach.store.presets()) <= 1:
            raise HTTPException(409, "Keep at least one preset")
        return {"deleted": outreach.store.delete_preset(pid)}

    @app.put("/api/outreach/settings")
    def outreach_settings(body: OutreachSettingsIn):
        return oe(outreach.update_settings, body.model_dump(exclude_none=True))

    @app.put("/api/outreach/keys/{name}")
    def outreach_key(name: str, body: KeyIn):
        """Store (or, empty, remove) your own key for a recruiter source, in the macOS Keychain. Never returned."""
        if name not in OUTREACH_KEYS:
            raise HTTPException(404)
        try:
            store_key(name, body.key.strip() or None)
        except Exception as e:  # noqa: BLE001 - no keychain (Linux, containers)
            raise HTTPException(503, f"Couldn't use the keychain here ({type(e).__name__}); set "
                                     f"{OUTREACH_KEYS[name][0]} in the environment instead") from e
        db.log(f"Outreach: {name} key {'saved' if body.key.strip() else 'removed'}", "dashboard")
        return outreach.settings()

    # ------------------------------------------------------------ Outlook or Gmail (read-only)
    from ..mail import Mail, MailError

    mail = c.mail if getattr(c, "mail", None) is not None else Mail(c.settings, db, c.llm)

    def me(fn, *a):  # noqa: ANN001, ANN002, ANN202
        try:
            return fn(*a)
        except MailError as e:
            return JSONResponse({"detail": e.detail}, status_code=e.status)

    @app.get("/api/mail")
    def mail_status():
        """Which mailbox (Outlook or Gmail), whether it is connected, when it last synced, and exactly what is read."""
        return mail.status()

    @app.get("/api/mail/gmail/callback", include_in_schema=False)
    def gmail_callback(request: Request):
        """Google's sign-in returns here on the server (the browser carries the signed-in session)."""
        q = {k: v for k, v in request.query_params.items() if k in ("state", "code", "error")}
        ok = mail.gmail_callback(q)
        msg = ("Gmail connected. You can close this tab." if ok and "code" in q else
               "Sign-in was not completed." if ok else "This link is not from the sign-in InternPilot started.")
        return HTMLResponse(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                            f"<title>InternPilot</title><body style='background:#0c0c0c;color:#ededed;font:15px system-ui;"
                            f"margin:3em'><p>{msg}</p><p><a href='/settings/email' style='color:#ededed'>Back to "
                            f"InternPilot</a></p>", status_code=200 if ok else 400)

    @app.post("/api/mail/connect")
    def mail_connect():
        """Start the sign-in: Microsoft's device code, or a link to Google's page. You sign in there yourself."""
        return me(mail.connect)

    @app.post("/api/mail/gmail-secret")
    def mail_gmail_secret(body: GmailSecretIn):
        """Keep the Google OAuth client secret in the Keychain (never config.yaml); it is never sent back."""
        return me(mail.set_gmail_secret, body.client_secret)

    @app.post("/api/mail/cancel")
    def mail_cancel():
        return mail.cancel_sign_in()

    @app.post("/api/mail/disconnect")
    def mail_disconnect():
        return me(mail.disconnect)

    @app.post("/api/mail/sync")
    def mail_sync():
        return me(lambda: {"result": mail.sync(), "status": mail.status()})

    @app.get("/api/mail/destinations")
    def mail_destinations():
        from ..mail.destinations import destinations
        return destinations(db)

    @app.post("/api/mail/destinations/{eid}")
    def save_receipt_location(eid: int, body: ReceiptLocationIn):
        from ..mail.destinations import save_location
        if not save_location(db, eid, body.city):
            raise HTTPException(404)
        return {"ok": True}

    @app.get("/api/mail/emails")
    def mail_emails(limit: int = Query(100, ge=1, le=500)):
        return mail.recent(limit)

    @app.post("/api/mail/emails/{eid}/dismiss")
    def mail_dismiss(eid: int):
        if not mail.dismiss(eid):
            raise HTTPException(404)
        return {"ok": True}

    # ------------------------------------------------------------ candidate profile
    @app.get("/api/profile")
    def profile():
        return manage.profile_view(c)

    @app.put("/api/profile/facts")
    def put_facts(body: FactsIn):
        return guarded(lambda: manage.update_facts(c, body.facts))

    @app.get("/api/profile/export")
    def export_profile():
        data = manage.export_profile(c)
        return Response(data, media_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="internpilot-profile.zip"', "Cache-Control": "no-store"})

    @app.post("/api/profile/delete")
    def delete_profile(body: ConfirmIn):
        return guarded(lambda: manage.delete_profile(c, body.confirm))

    @app.put("/api/profile/{section}")
    def put_profile(section: str, body: dict[str, Any]):
        return guarded(lambda: manage.update_profile(c, section, body.get("value")))

    @app.get("/api/profile/resume")
    def resume_file(download: bool = False, version: int | None = None):
        if version is not None:
            store = manage.resumes(c)
            row = store.get(version)
            p = store.file(row) if row else None
            name = row["filename"] if row else "resume.pdf"
        else:
            p = Path(c.settings.application.resume_path)
            row = manage.resumes(c).active()
            name = row["filename"] if row else p.name
        if p is None or not p.exists():
            raise HTTPException(404)
        disp = "attachment" if download else "inline"
        safe = re.sub(r"[^\w.\- ]", "_", name or "resume.pdf")
        return FileResponse(p, media_type="application/pdf", headers={
            "Cache-Control": "no-store", "Content-Disposition": f'{disp}; filename="{safe}"'})

    # ------------------------------------------------------------ tailored résumés (decision 078)
    def tailored() -> Any:
        from ..agents.application import _upload_name
        from ..tailoring import TailoredStore

        return TailoredStore(c.db, c.settings.data_path, _upload_name(c.db, c.settings.application.resume_path))

    def _version(row: dict[str, Any]) -> dict[str, Any]:
        return {"id": row["id"], "job_id": row["job_id"], "created_at": row["created_at"], "coverage": row["coverage"],
                "approved": bool(row["approved"]), "keywords": json.loads(row["keywords"] or "{}")}

    @app.get("/api/jobs/{job_id}/resume-fit")
    def resume_fit(job_id: str):
        from ..tailoring import coverage

        job = c.db.get_job(job_id)
        if job is None:
            raise HTTPException(404)
        return {"fit": coverage(c.profile.p, job.title, job.description or ""),
                "has_description": bool((job.description or "").strip()), "mode": c.settings.application.tailor,
                "versions": [_version(r) for r in tailored().rows(job_id)]}

    @app.post("/api/jobs/{job_id}/tailored-resume")
    def tailored_create(job_id: str, approve: bool = False):
        job = c.db.get_job(job_id)
        if job is None:
            raise HTTPException(404)
        if not (job.description or "").strip():
            raise HTTPException(409, "This posting has no description to tailor to.")
        return _version(tailored().create(job, c.profile.p, approve=approve))

    @app.post("/api/tailored-resumes/{vid}/approve")
    def tailored_approve(vid: int):
        try:
            return _version(tailored().approve(vid))
        except KeyError:
            raise HTTPException(404) from None

    @app.delete("/api/jobs/{job_id}/tailored-resume/approval")
    def tailored_unapprove(job_id: str):
        tailored().unapprove(job_id)
        return {"ok": True}

    @app.get("/api/tailored-resumes/{vid}/file")
    def tailored_file(vid: int, format: str = "pdf", download: bool = False):  # noqa: A002
        store = tailored()
        row = store.get(vid)
        if row is None or format not in ("pdf", "docx"):
            raise HTTPException(404)
        p = store.pdf_path(row) if format == "pdf" else store.docx_path(row)
        if not p.exists():
            raise HTTPException(404)
        media = "application/pdf" if format == "pdf" else \
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        disp = "attachment" if download or format == "docx" else "inline"
        return FileResponse(p, media_type=media, headers={"Cache-Control": "no-store",
                                                          "Content-Disposition": f'{disp}; filename="{p.name}"'})

    @app.post("/api/profile/resume")
    async def upload_resume(file: UploadFile = File(...)):
        data = await file.read(10 * 1024 * 1024 + 1)
        return await asyncio.to_thread(guarded, lambda: manage.upload_resume(c, data, file.filename or "resume.pdf"))

    @app.post("/api/profile/resumes/{rid}/activate")
    def resume_activate(rid: int):
        return guarded(lambda: manage.activate_resume(c, rid))

    @app.delete("/api/profile/resumes/{rid}")
    def resume_delete(rid: int):
        return guarded(lambda: manage.delete_resume(c, rid))

    @app.post("/api/profile/resumes/{rid}/review")
    async def resume_review(rid: int, force: bool = False):
        # One model call per resume version (cached), so it runs off the event loop.
        return await asyncio.to_thread(guarded, lambda: manage.resume_review(c, rid, force))

    @app.post("/api/profile/resumes/{rid}/apply")
    async def resume_apply(rid: int, body: ResumeApplyIn):
        return await asyncio.to_thread(guarded, lambda: manage.resume_apply(c, rid, body.sections))

    @app.get("/receipts/{name}")
    def receipt(name: str):
        p = (c.settings.receipts_dir / name).resolve()
        if c.settings.receipts_dir.resolve() not in p.parents or not p.exists():
            raise HTTPException(404)
        return FileResponse(p)

    # Client-side routes (/explorer, /pipeline, ...) all load the single-page app.
    @app.get("/{path:path}", include_in_schema=False)
    def spa_routes(path: str):
        if path == "favicon.svg" and (DIST / "favicon.svg").exists():
            return FileResponse(DIST / "favicon.svg", media_type="image/svg+xml",
                                headers={"Cache-Control": "public, max-age=86400"})
        if path.startswith(("api/", "receipts/", "assets/")):
            raise HTTPException(404)
        return spa()

    return app


def _cloud_routes(app: FastAPI, cloud: CloudAuth) -> None:
    """Sign-in pages and session management, present only when the dashboard is on the internet."""
    from fastapi import Form
    from fastapi.responses import RedirectResponse

    def ip(request: Request) -> str:
        return request.client.host if request.client else "?"

    def same_site(request: Request) -> bool:
        origin = request.headers.get("origin")
        return origin is None or origin.lower() == cloud.origin

    def page(html: str, status: int = 200) -> HTMLResponse:
        return HTMLResponse(html, status_code=status, headers={"Cache-Control": "no-store"})

    def signed_in(token: str) -> RedirectResponse:
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(value=token, **cloud.cookie_kwargs())
        return resp

    @app.get("/login", include_in_schema=False)
    def login_form(request: Request):
        if not cloud.configured():
            return page(login_page("This account isn't set up yet. Open the setup link from the server."))
        if cloud.check(request.cookies.get(COOKIE)):
            return RedirectResponse("/", status_code=303)
        return page(login_page())

    @app.post("/login", include_in_schema=False)
    def login(request: Request, password: str = Form(""), code: str = Form("")):
        if not same_site(request):
            return page(login_page("Refused: that request came from another site."), 403)
        try:
            token = cloud.sign_in(password, code, ip(request), request.headers.get("user-agent", ""))
        except TooManyAttempts as e:
            return page(login_page(str(e)), 429)
        except ValueError as e:
            return page(login_page(str(e)), 401)
        return signed_in(token)

    @app.get("/setup", include_in_schema=False)
    def setup_form(token: str = ""):
        return page(setup_page(cloud, token))

    @app.post("/setup", include_in_schema=False)
    def setup(request: Request, token: str = Form(""), password: str = Form(""), password2: str = Form(""),
              code: str = Form("")):
        if not same_site(request):
            return page(setup_page(cloud, token, "Refused: that request came from another site."), 403)
        try:
            session = cloud.complete_setup(token, password, password2, code, ip(request))
        except TooManyAttempts as e:
            return page(setup_page(cloud, token, str(e)), 429)
        except ValueError as e:
            return page(setup_page(cloud, token, str(e)), 400)
        return signed_in(session)

    @app.get("/api/auth/sessions")
    def auth_sessions():
        return {"sessions": cloud.sessions(), "public_url": cloud.public_url}

    @app.post("/api/auth/logout")
    def logout(request: Request, body: dict[str, Any] | None = None):
        cloud.sign_out(request.cookies.get(COOKIE), everywhere=bool((body or {}).get("everywhere")))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, path="/")
        return resp


"""Local dashboard: FastAPI JSON API + a single-page UI (static/index.html)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from ..core import lifecycle
from ..models import JobStatus

STATIC = Path(__file__).parent / "static"


class AnswerIn(BaseModel):
    answer: str


class BulkIn(BaseModel):
    ids: list[str]
    action: str


class ActionIn(BaseModel):
    action: str


def create_app(container) -> FastAPI:
    c = container
    db = c.db
    app = FastAPI(title="InternPilot", docs_url="/api/docs")

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (STATIC / "index.html").read_text()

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

    @app.get("/api/jobs")
    def jobs(status: str | None = None, company: str | None = None, q: str | None = None,
             min_score: float | None = None, days: int | None = None, order: str = "score DESC", limit: int = 300):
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
        j = db.get_job(job_id)
        if not j:
            raise HTTPException(404)
        return {"job": j.model_dump(mode="json"),
                "applications": [a.model_dump(mode="json") for a in db.list_applications(job_id)],
                "transitions": db.transitions(job_id)}

    @app.post("/api/jobs/{job_id}/action")
    def job_action(job_id: str, body: ActionIn):
        j = db.get_job(job_id)
        if not j:
            raise HTTPException(404)
        a = body.action
        target = {"approve": JobStatus.QUEUED_AUTO, "retry": JobStatus.QUEUED_AUTO,
                  "not_submitted": JobStatus.QUEUED_AUTO, "mark_submitted": JobStatus.SUBMITTED,
                  "skip": JobStatus.SKIPPED}.get(a)
        if target is not None:
            if j.status == JobStatus.SUBMIT_UNCERTAIN and a in {"approve", "retry"}:
                raise HTTPException(409, "Submit was clicked for this job; say whether it went through first")
            if not lifecycle.allowed(j.status, target, "user"):
                raise HTTPException(409, f"cannot {a} a job that is {j.status.value}")
            if a in {"not_submitted", "mark_submitted"}:
                db.clear_uncertain(job_id, submitted=a == "mark_submitted")
            db.set_job_status(job_id, target, actor="user", reason=f"dashboard: {a}")
        elif a == "human":
            db.set_state("human_request", job_id)
            c.supervisor._wake.set()
        else:
            raise HTTPException(400, "unknown action")
        db.log(f"User action '{a}' on {j.company}", "dashboard", job_id=job_id)
        return {"ok": True}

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
                db.set_job_status(jid, target, actor="user", reason=f"dashboard bulk: {body.action}")
                done += 1
        db.log(f"User bulk '{body.action}' on {done} jobs", "dashboard", data={"ids": body.ids[:500]})
        if done and body.action == "approve":
            c.supervisor._wake.set()
        return {"ok": True, "changed": done}

    @app.get("/api/applications")
    def applications(limit: int = 300):
        out = []
        for a in db.list_applications(limit=limit):
            d = a.model_dump(mode="json")
            j = db.get_job(a.job_id)
            d["company"], d["title"] = (j.company, j.title) if j else ("?", "?")
            d["score"] = j.score if j else None
            out.append(d)
        return out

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
        if not body.answer.strip():
            raise HTTPException(400, "empty answer")
        db.answer_question(qid, body.answer.strip())
        c.profile.invalidate_kb()
        return {"ok": True}

    @app.get("/api/kb")
    def kb():
        return db.kb_all()

    @app.get("/api/events")
    def events(after_id: int = 0, limit: int = 150):
        return db.events(after_id, limit)

    @app.get("/api/usage")
    def usage():
        u = db.usage_summary()
        u["budget_usd"] = c.settings.llm.daily_budget_usd
        return u

    @app.post("/api/control")
    def control(body: ActionIn):
        a = body.action
        if a in {"start", "resume"}:
            c.supervisor.set_mode("running")
        elif a == "pause":
            c.supervisor.set_mode("paused")
        elif a == "stop":
            c.supervisor.set_mode("stopped")
        elif a == "run_now":
            db.set_state("run_now", "1")
            c.supervisor._wake.set()
        else:
            raise HTTPException(400, "unknown action")
        return {"mode": c.supervisor.mode}

    @app.get("/receipts/{name}")
    def receipt(name: str):
        p = (c.settings.receipts_dir / name).resolve()
        if c.settings.receipts_dir.resolve() not in p.parents or not p.exists():
            raise HTTPException(404)
        return FileResponse(p)

    return app

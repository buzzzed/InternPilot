"""The Daily Flight Report: what InternPilot did for this person in the last day (or week), from the database
alone. No model call, nothing estimated except the clearly labelled time saved."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, select

from ..models import JobStatus
from ..schema import applications, emails, jobs, outreach_contacts
from .queries import NOT_ELIGIBLE, attention

# Assumption behind "time saved", shown with the number: a student filling one internship form by hand.
MANUAL_MINUTES_PER_APPLICATION = 20
QUALIFIED_SCORE = 60.0
RESPONSE_KINDS = ("interview", "assessment", "recruiter_response", "rejection", "status_update")


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat()


def flight_report(db, hours: int = 24) -> dict[str, Any]:  # noqa: ANN001
    hours = max(1, min(int(hours), 24 * 31))
    since = _iso(datetime.now(timezone.utc) - timedelta(hours=hours))
    J, A, E, C = jobs.c, applications.c, emails.c, outreach_contacts.c

    def count(q) -> int:  # noqa: ANN001
        return int(db._one(q)["n"] or 0)

    new = J.discovered_at >= since
    discovered = count(select(func.count().label("n")).select_from(jobs).where(new, J.duplicate_of.is_(None)))
    qualified_q = and_(new, J.status.not_in(NOT_ELIGIBLE), J.score >= QUALIFIED_SCORE)
    qualified = count(select(func.count().label("n")).select_from(jobs).where(qualified_q))
    top = db._all(select(J.id, J.company, J.title, J.score, J.location).where(qualified_q)
                  .order_by(J.score.desc(), J.discovered_at.desc()).limit(5))

    finished = and_(A.finished_at >= since, A.status != "running")
    by_status = {r["status"]: int(r["n"]) for r in db._all(
        select(A.status, func.count(func.distinct(A.job_id)).label("n")).where(finished).group_by(A.status))}
    submitted = by_status.get(JobStatus.SUBMITTED.value, 0)
    prepared = by_status.get(JobStatus.DRY_RUN_OK.value, 0)

    recruiters = count(select(func.count().label("n")).select_from(outreach_contacts)
                       .where(C.found_at >= since, C.dismissed == 0))
    mail = {r["kind"]: int(r["n"]) for r in db._all(
        select(E.kind, func.count().label("n")).where(E.received_at >= since, E.dismissed == 0,
                                                      E.kind.in_(RESPONSE_KINDS)).group_by(E.kind))}
    upcoming = db._all(select(E.id, E.kind, E.company, E.subject, E.received_at, E.web_link)
                       .where(E.kind.in_(("interview", "assessment")), E.dismissed == 0, E.action.is_not(None))
                       .order_by(E.received_at.desc()).limit(5))

    att = attention(db)["counts"]
    review = sum(int(v or 0) for v in att.values())
    minutes = (submitted + prepared) * MANUAL_MINUTES_PER_APPLICATION

    actions: list[dict[str, str]] = []
    if mail.get("interview") or mail.get("assessment"):
        actions.append({"label": "Reply to interview and assessment emails", "to": "/applications"})
    if review:
        actions.append({"label": f"Clear {review} item{'s' if review != 1 else ''} in Needs Attention", "to": "/attention"})
    if prepared:
        actions.append({"label": f"Review {prepared} filled application{'s' if prepared != 1 else ''} and apply",
                        "to": "/applications"})
    if qualified and not (submitted or prepared):
        actions.append({"label": "Pick new matches to apply to", "to": "/explore"})
    if recruiters:
        actions.append({"label": "Look over newly found recruiters", "to": "/outreach"})

    return {
        "hours": hours, "since": since,
        "discovered": discovered, "qualified": qualified, "top_matches": top,
        "submitted": submitted, "prepared": prepared,
        "failed": by_status.get(JobStatus.FAILED.value, 0),
        "uncertain": by_status.get(JobStatus.SUBMIT_UNCERTAIN.value, 0),
        "needs_review": review,
        "recruiters_found": recruiters,
        "responses": mail, "upcoming": upcoming,
        "time_saved_minutes": minutes,
        "time_saved_basis": f"{MANUAL_MINUTES_PER_APPLICATION} minutes per application filled for you (an estimate)",
        "next_actions": actions[:4],
    }

"""Read models for the dashboard: aggregates and pages computed in the database, never whole tables in memory."""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import and_, func, or_, select

from ..core.lifecycle import CHECKPOINTS, STATUS_LIFECYCLE, Lifecycle
from ..models import JobStatus
from ..schema import applications, events, jobs, llm_usage, pending_questions, state_transitions, submit_authorizations
from .stops import stop_reason

ROOT = Path(__file__).resolve().parents[2]
from ..agents.matching import WEIGHTS  # noqa: E402

NOT_ELIGIBLE = ("rejected", "duplicate", "expired")
LIFECYCLE_ORDER = [s.value for s in Lifecycle]
_ROLE_RX = [
    ("AI / ML", re.compile(r"\b(machine learning|ml|ai|artificial intelligence|deep learning|data scien|llm|nlp|"
                           r"computer vision|research)\b", re.I)),
    ("Embedded / Firmware", re.compile(r"\b(embedded|firmware|fw|rtos|microcontroller)\b", re.I)),
    ("Hardware", re.compile(r"\b(hardware|asic|fpga|silicon|rtl|verification|electrical|circuit|chip|vlsi|"
                            r"analog|pcb|soc)\b", re.I)),
    ("Software", re.compile(r"\b(software|swe|developer|backend|back-end|frontend|front-end|full[- ]?stack|"
                            r"platform|infrastructure|devops|sre|mobile|web)\b", re.I)),
]


def role_of(title: str) -> str:
    for name, rx in _ROLE_RX:
        if rx.search(title or ""):
            return name
    return "Other"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.isoformat()


def _seconds(a: str | None, b: str | None) -> float | None:
    if not a or not b:
        return None
    try:
        return max(0.0, (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds())
    except ValueError:
        return None


# ------------------------------------------------------------------ score explanation

def explain(job: dict) -> dict[str, Any]:
    """Structure the matcher's explanation: per-component points, which of the candidate's skills matched,
    which requirements are missing, and any eligibility rejections."""
    text = job.get("explanation") or ""
    breakdown = job.get("score_breakdown") or {}
    if isinstance(breakdown, str):
        try:
            breakdown = json.loads(breakdown or "{}")
        except ValueError:
            breakdown = {}
    out: dict[str, Any] = {
        "components": [{"name": k, "points": round(float(breakdown.get(k, 0) or 0), 1), "max": m}
                       for k, m in WEIGHTS.items() if k in breakdown],
        "matched": [], "missing": [], "closest_experience": None, "interest": None, "location": None,
        "rejections": [], "priority": text.startswith("PRIORITY"), "notes": [],
    }
    if text.startswith("REJECTED: "):
        head, _, text = text[len("REJECTED: "):].partition(" | ")
        out["rejections"] = [r.strip() for r in head.split(";") if r.strip()]
    match = job.get("match") or {}
    if isinstance(match, str):
        try:
            match = json.loads(match or "{}")
        except ValueError:
            match = {}
    if match.get("version"):
        # Structured result (matching v2+): eligibility kept apart from fit and from the person's preferences.
        elig = match.get("eligibility") or {}
        out.update({"version": match["version"], "eligibility": elig.get("status"),
                    "uncertain": elig.get("uncertain") or [], "conflicts": match.get("conflicts") or [],
                    "related": match.get("related") or [], "preferred_have": match.get("preferred_have") or [],
                    "confidence": match.get("confidence")})
        text = re.sub(r"(^| \| )(not your preference|eligibility unclear): [^|]*", "", text)
    for part in re.split(r"\s*[|;]\s*", text):
        part = part.strip()
        if part.startswith("skills match:"):
            out["matched"] = [x.strip() for x in part.split(":", 1)[1].split(",") if x.strip()]
        elif part.startswith("not on resume:"):
            out["missing"] = [x.strip() for x in part.split(":", 1)[1].split(",") if x.strip()]
        elif part.startswith("closest experience:"):
            out["closest_experience"] = part.split(":", 1)[1].strip()
        elif part.startswith("interest:"):
            out["interest"] = part.split(":", 1)[1].strip()
        elif part.startswith(("transferable:", "preferred skills you have:")):
            continue
        elif part.startswith("preferred location:"):
            out["location"] = part.split(":", 1)[1].strip()
        elif part and not re.match(r"^(PRIORITY|skills \d|[a-z]+ \d+(\.\d+)?/\d+)", part):
            out["notes"].append(part)
    return out


# ------------------------------------------------------------------ overview

def overview(db, settings, started_at: float | None, heartbeat: float | None) -> dict[str, Any]:  # noqa: ANN001
    J, A, U = jobs.c, applications.c, llm_usage.c
    counts = db.job_counts()
    total = sum(counts.values())
    eligible = total - sum(counts.get(s, 0) for s in NOT_ELIGIBLE)
    avg_score = db._one(select(func.avg(J.score).label("v")).where(
        J.score.is_not(None), J.status.not_in(NOT_ELIGIBLE)))["v"]
    since24 = _iso(_now() - timedelta(hours=24))
    n24 = db._one(select(func.count().label("n")).select_from(applications).where(
        A.finished_at >= since24, A.status.not_in(("running", "cancelled"))))["n"]
    recent = db._all(select(A.started_at, A.finished_at).where(A.finished_at.is_not(None))
                     .where(A.status != "cancelled").order_by(A.id.desc()).limit(500))
    durs = [d for d in (_seconds(r["started_at"], r["finished_at"]) for r in recent) if d is not None]
    spend = db._one(select(func.coalesce(func.sum(U.cost_usd), 0).label("c"),
                           func.coalesce(func.sum(U.input_tokens + U.output_tokens), 0).label("t")))
    verified = counts.get(JobStatus.SUBMITTED.value, 0)
    day = func.substr(A.started_at, 1, 10)
    since30 = _iso(_now() - timedelta(days=30))
    daily_rows = db._all(select(day.label("day"), A.status, func.count().label("n")).where(A.started_at >= since30)
                         .group_by(day, A.status).order_by(day))
    daily: dict[str, dict[str, Any]] = {}
    for r in daily_rows:
        d = daily.setdefault(r["day"], {"day": r["day"]})
        d[r["status"]] = d.get(r["status"], 0) + r["n"]
    alive = heartbeat is not None and time.time() - heartbeat < 45
    return {
        "discovered": total,
        "eligible": eligible,
        "verified": verified,
        "in_progress": counts.get(JobStatus.APPLYING.value, 0),
        "awaiting_verification": counts.get(JobStatus.SUBMIT_UNCERTAIN.value, 0),
        "failed": counts.get(JobStatus.FAILED.value, 0),
        "retry_scheduled": counts.get(JobStatus.RETRY_SCHEDULED.value, 0),
        "review_queue": counts.get(JobStatus.QUEUED_REVIEW.value, 0),
        "dry_run_ready": counts.get(JobStatus.DRY_RUN_OK.value, 0),
        "avg_match_score": round(float(avg_score), 1) if avg_score is not None else None,
        "applications_last_24h": n24,
        "applications_per_hour": round(n24 / 24, 2),
        "avg_application_s": round(sum(durs) / len(durs), 1) if durs else None,
        "application_samples": len(durs),
        "total_usd": round(float(spend["c"]), 4),
        "total_tokens": int(spend["t"]),
        "usd_per_verified": round(float(spend["c"]) / verified, 4) if verified else None,
        "agent_alive": alive,
        "uptime_s": round(time.time() - started_at) if (alive and started_at) else None,
        "daily": list(daily.values()),
        "live_submissions": settings.application.auto_submit and not settings.application.dry_run,
    }


# ------------------------------------------------------------------ explorer

# Role families for the Explore filter: matched on the title (what the employer calls the role).
ROLES: dict[str, tuple[str, ...]] = {
    "software": ("software", "swe", "developer", "full stack", "full-stack", "backend", "back-end", "frontend",
                 "front-end", "mobile", "web", "platform", "infrastructure", "devops", "cloud", "site reliability"),
    "hardware": ("hardware", "electrical", "circuit", "pcb", "analog", "rf ", "power electronics", "asic", "fpga",
                 "verification", "validation", "silicon", "chip", "soc", "vlsi", "physical design", "layout"),
    "embedded": ("embedded", "firmware", "low-level", "kernel", "driver", "bsp", "rtos", "microcontroller"),
    "ai_ml": ("machine learning", "ml ", " ml", "ai ", " ai", "artificial intelligence", "deep learning",
              "computer vision", "nlp", "llm", "perception", "data scien", "research scien"),
    "robotics": ("robot", "autonomy", "autonomous", "controls", "mechatronic", "motion", "drone", "uav"),
    "architecture": ("architecture", "cpu", "gpu", "performance", "compiler", "risc", "computer engineer"),
    "quant": ("quant", "trading", "trader", "fintech", "financial engineer", "algorithmic"),
    "systems": ("systems", "system engineer", "integration", "test engineer", "reliability", "networking", "security"),
    "data": ("data engineer", "analytics", "data analyst", "database"),
}


def role_words() -> dict[str, tuple[str, ...]]:
    """Role filter: the software/hardware groups above plus every field in knowledge/engineering.yaml."""
    from ..knowledge import kb

    out = dict(ROLES)
    for key, d in kb().disciplines.items():
        out.setdefault(key, tuple(d.roles))
    return out


def industry_companies(industry: str) -> list[str]:
    """Lower-cased names and aliases of directory employers in an industry (sources/employers.yaml)."""
    from ..sources import directory

    names: list[str] = []
    for e in directory.load():
        if (e.industry or "").lower() == industry.lower():
            names += [e.name.lower()] + [a.lower() for a in e.aliases]
    return names


SORTS = {"company": jobs.c.company, "title": jobs.c.title, "location": jobs.c.location, "score": jobs.c.score,
         "posted_at": jobs.c.posted_at, "discovered_at": jobs.c.discovered_at, "status": jobs.c.status,
         "ats": jobs.c.ats, "lifecycle": jobs.c.lifecycle}
LIST_COLS = [jobs.c.id, jobs.c.company, jobs.c.title, jobs.c.location, jobs.c.remote, jobs.c.score, jobs.c.posted_at,
             jobs.c.discovered_at, jobs.c.status, jobs.c.lifecycle, jobs.c.ats, jobs.c.apply_url, jobs.c.url,
             jobs.c.explanation, jobs.c.score_breakdown, jobs.c.retry_count, jobs.c.source, jobs.c.season,
             jobs.c.workplace, jobs.c.compensation, jobs.c.last_seen_at, jobs.c.updated_at, jobs.c.closed_at,
             jobs.c.kind, jobs.c.match, jobs.c.source_confidence]


@dataclass
class Filters:
    """Explore's filters. Every Apply-all uses the same object, so it acts on exactly what the list shows."""
    q: str | None = None
    status: list[str] | None = None
    ats: list[str] | None = None
    min_score: float | None = None
    company: str | None = None
    role: str | None = None
    location: str | None = None
    season: str | None = None
    posted_days: int | None = None
    found_after: str | None = None   # ISO time: postings InternPilot first found after it ("new since last visit")
    kind: str | None = None          # "internship" | "coop"
    industry: str | None = None      # directory industry (sources/employers.yaml)


def jobs_page(db, q: str | None = None, status: list[str] | None = None, lifecycle: list[str] | None = None,  # noqa: ANN001
              ats: list[str] | None = None, min_score: float | None = None, max_score: float | None = None,
              sort: str = "score", desc: bool = True, offset: int = 0, limit: int = 50,
              f: Filters | None = None, catalog_db: str | None = None) -> dict[str, Any]:
    J = jobs.c
    f = f or Filters(q=q, status=status, ats=ats, min_score=min_score)
    cond = _job_filters(f)
    if lifecycle:
        cond.append(J.lifecycle.in_(lifecycle))
    if max_score is not None:
        cond.append(J.score <= max_score)
    where = and_(*cond) if cond else None
    count_q = select(func.count().label("n")).select_from(jobs)
    page_q = select(*LIST_COLS)
    if where is not None:
        count_q, page_q = count_q.where(where), page_q.where(where)
    col: Any = SORTS.get(sort, J.score)
    if sort == "company":
        col = func.lower(J.company)
        if db.dialect == "postgresql":
            col = col.collate("C")
    key = col.desc().nulls_last() if desc else col.asc().nulls_first()
    rows = db._all(page_q.order_by(key, J.id).offset(max(0, offset)).limit(max(1, min(limit, 200))))
    items = []
    cancelled = db.cancelled_ids()
    for r in rows:
        e = explain(r)
        items.append({**{k: v for k, v in r.items() if k not in {"explanation", "score_breakdown", "match"}},
                      "matched": e["matched"], "missing": e["missing"], "rejections": e["rejections"],
                      "priority": e["priority"], "conflicts": e.get("conflicts", []),
                      "uncertain": e.get("uncertain", []), "eligibility": e.get("eligibility"),
                      "related": e.get("related", []),
                      "cancelling": r["status"] == JobStatus.APPLYING.value and r["id"] in cancelled})
    facets = {
        "status": {r["status"]: r["n"] for r in db._all(select(J.status, func.count().label("n")).group_by(J.status))},
        "ats": {r["ats"] or "unknown": r["n"] for r in db._all(select(J.ats, func.count().label("n")).group_by(J.ats))},
        "season": {r["season"]: r["n"] for r in db._all(
            select(J.season, func.count().label("n")).where(J.season.is_not(None), J.season != "",
                                                             J.status.in_(ELIGIBLE)).group_by(J.season))},
    }
    total = db._one(count_q)["n"]
    out = {"total": total, "offset": offset, "limit": limit, "items": items, "facets": facets}
    if f.q:
        out["search"] = search_scope(db, f.q, total, catalog_db)
    return out


def search_scope(db, q: str, shown: int, catalog_db: str | None = None) -> dict[str, Any]:  # noqa: ANN001
    """What a search found beyond the current filters, so the page can tell apart "hidden by your filters",
    "closed", "the employer is read but lists nothing matching" and "not discovered at all"."""
    from ..schema import employers

    J, E = jobs.c, employers.c
    by_status = {r["status"]: r["n"] for r in db._all(
        select(J.status, func.count().label("n")).where(and_(*text_match(q))).group_by(J.status))}
    matched = sum(by_status.values())
    terms = search_terms(q)
    emp_rows = db._all(select(E.name, E.ats, E.token, E.enabled, E.last_success_at, E.last_attempt_at, E.failures,
                              E.last_error, E.internships, E.next_sync_at)
                       .where(or_(*[func.lower(E.name).like(f"%{t}%") for t in terms[:4] if len(t) >= 3]))
                       .order_by(E.internships.desc().nulls_last()).limit(5)) if terms else []
    # The employer directory's view (monitored / verified none / unavailable / pending / unsupported / third-party),
    # which also covers accounts that read the shared catalog and have no boards of their own.
    found: list[dict[str, Any]] = []
    if terms:
        from .companies import companies_page

        name_q = " ".join(t for t in terms if len(t) >= 2)
        found = [{k: x[k] for k in ("name", "status", "open", "last_verified_at", "careers_url", "university_url",
                                    "limitations", "platform")}
                 for x in companies_page(db, catalog_db, q=name_q, limit=3)["items"]] if name_q else []
    return {"terms": terms, "matched": matched, "hidden": max(0, matched - shown), "by_status": by_status,
            "employers": emp_rows, "companies": found}


ELIGIBLE = ["queued_review", "queued_auto", "applying", "retry_scheduled", "dry_run_ok", "submitted", "needs_input",
            "needs_human", "needs_login", "submit_uncertain", "failed"]


# Words that say "internship" or "company" rather than which one: every posting here is an internship, and
# "NVIDIA Corporation" should find postings stored as "NVIDIA".
_FILLER = {"intern", "interns", "internship", "internships", "job", "jobs", "role", "roles", "position", "positions",
           "opening", "openings", "posting", "postings", "at", "in", "for", "the", "a", "an", "of", "and", "&",
           "inc", "llc", "ltd", "corp", "corporation", "co", "company", "technologies", "technology", "careers"}


def search_terms(q: str) -> list[str]:
    words = [w for w in re.split(r"[\s,;/|]+", (q or "").lower()) if w]
    terms = [w.strip(".()") for w in words if w.strip(".()") not in _FILLER]
    return [t for t in terms if t] or [w.strip(".()") for w in words if w.strip(".()")]


def text_match(q: str) -> list:
    """Every word of the search must appear in the company, title or location (any order)."""
    J = jobs.c
    out = []
    for t in search_terms(q)[:8]:
        pat = f"%{t.replace('%', '')}%"
        out.append(or_(func.lower(J.company).like(pat), func.lower(J.title).like(pat), func.lower(J.location).like(pat)))
    return out


def _job_filters(f: Filters) -> list:
    J = jobs.c
    cond: list = []
    if f.q:
        cond.extend(text_match(f.q))
    if f.status:
        cond.append(J.status.in_(f.status))
    if f.ats:
        cond.append(J.ats.in_(f.ats))
    if f.min_score is not None:
        cond.append(J.score >= f.min_score)
    if f.company:
        cond.append(func.lower(J.company) == f.company.lower())
    roles = role_words() if f.role else {}
    if f.role and f.role in roles:
        t = func.lower(" " + J.title + " ")
        cond.append(or_(*[t.like(f"%{k}%") for k in roles[f.role]]))
    if f.kind in ("coop", "internship"):
        t = func.lower(J.title)
        coop = or_(t.like("%co-op%"), t.like("%coop%"), t.like("%co op%"))
        cond.append(coop if f.kind == "coop" else ~coop)
    if f.industry:
        names = industry_companies(f.industry)
        cond.append(func.lower(J.company).in_(names or ["\x00"]))
    if f.location:
        if f.location == "remote":
            cond.append(or_(J.workplace == "remote", J.remote == 1))
        else:
            cond.append(or_(*[func.lower(J.location).like(f"%{x.strip().lower()}%") for x in f.location.split("|")
                              if x.strip()]))
    if f.season:
        cond.append(J.season == f.season)
    if f.posted_days:
        # The employer's own posting date. Postings without one are left out rather than shown as new.
        cond.append(J.posted_at >= (datetime.now(timezone.utc) - timedelta(days=f.posted_days)).isoformat())
    if f.found_after:
        cond.append(J.discovered_at > f.found_after)
    return cond


def apply_candidates(db, allowed: set[str], ids: list[str] | None = None, q: str | None = None,  # noqa: ANN001
                     status: list[str] | None = None, ats: list[str] | None = None,
                     min_score: float | None = None, cap: int = 2000,
                     f: Filters | None = None, skip: set[str] | None = None) -> tuple[list[str], dict[str, int]]:
    """Jobs an Apply action would queue: the given ids, or everything matching the filters, limited to the statuses
    in `allowed`, without the ones in `skip` (cancelled by the person). Returns (ids to queue, counts of the rest by
    status) so the caller can say what was left out."""
    J = jobs.c
    f = f or Filters(q=q, status=status, ats=ats, min_score=min_score)
    cond = [J.id.in_(ids)] if ids is not None else _job_filters(f)
    rows = db._all(select(J.id, J.status).where(and_(*cond)).order_by(J.score.desc().nulls_last(), J.id)
                   if cond else select(J.id, J.status).order_by(J.score.desc().nulls_last(), J.id))
    skip = skip or set()
    take = [r["id"] for r in rows if r["status"] in allowed and r["id"] not in skip][:cap]
    rest: dict[str, int] = {}
    for r in rows:
        why = r["status"] if r["status"] not in allowed else "cancelled" if r["id"] in skip else None
        if why:
            rest[why] = rest.get(why, 0) + 1
    return take, rest


BATCH_ACTIVE = {JobStatus.QUEUED_AUTO.value, JobStatus.APPLYING.value, JobStatus.RETRY_SCHEDULED.value}
SENT = {JobStatus.SUBMITTED.value, JobStatus.SUBMIT_UNCERTAIN.value}
NEEDS_YOU = {JobStatus.NEEDS_INPUT.value, JobStatus.NEEDS_HUMAN.value, JobStatus.NEEDS_LOGIN.value,
             JobStatus.SUBMIT_UNCERTAIN.value}


def batch_progress(db, ids: list[str]) -> dict[str, Any]:  # noqa: ANN001
    """How far the current Apply batch has got: done = no longer queued or being applied."""
    if not ids:
        return {"total": 0, "done": 0, "active": 0, "submitted": 0, "filled": 0, "needs_you": 0, "failed": 0,
                "cancelled": 0, "cancelling": 0, "other": 0}
    J = jobs.c
    st: dict[str, int] = {}
    marked = db.cancelled_ids()
    cancelled = cancelling = 0
    for i in range(0, len(ids), 500):
        for r in db._all(select(J.id, J.status).where(J.id.in_(ids[i:i + 500]))):
            if r["id"] in marked and r["status"] not in SENT:
                if r["status"] not in BATCH_ACTIVE:
                    cancelled += 1
                    continue
                cancelling += 1
            st[r["status"]] = st.get(r["status"], 0) + 1
    active = sum(n for k, n in st.items() if k in BATCH_ACTIVE)
    total = sum(st.values()) + cancelled
    out = {"total": total, "done": total - active, "active": active,
           "submitted": st.get(JobStatus.SUBMITTED.value, 0), "filled": st.get(JobStatus.DRY_RUN_OK.value, 0),
           "needs_you": sum(n for k, n in st.items() if k in NEEDS_YOU), "failed": st.get(JobStatus.FAILED.value, 0),
           "cancelled": cancelled, "cancelling": cancelling}
    out["other"] = out["done"] - out["submitted"] - out["filled"] - out["needs_you"] - out["failed"] - cancelled
    return out


def usage_for_job(db, job_id: str) -> dict[str, Any]:  # noqa: ANN001
    U = llm_usage.c
    r = db._one(select(func.count().label("calls"), func.coalesce(func.sum(U.cost_usd), 0).label("usd"),
                       func.coalesce(func.sum(U.input_tokens), 0).label("input_tokens"),
                       func.coalesce(func.sum(U.output_tokens), 0).label("output_tokens"),
                       func.coalesce(func.sum(U.cached), 0).label("cached")).where(U.job_id == job_id))
    by = db._all(select(U.purpose, func.count().label("calls"), func.coalesce(func.sum(U.cost_usd), 0).label("usd"))
                 .where(U.job_id == job_id).group_by(U.purpose))
    return {"calls": r["calls"], "usd": round(float(r["usd"]), 5), "input_tokens": int(r["input_tokens"]),
            "output_tokens": int(r["output_tokens"]), "cached": int(r["cached"]),
            "by_purpose": {b["purpose"]: {"calls": b["calls"], "usd": round(float(b["usd"]), 5)} for b in by}}


def _receipt_urls(paths: list[str]) -> list[str]:
    return [f"/receipts/{Path(p).name}" for p in paths if p]


def app_view(a) -> dict[str, Any]:  # noqa: ANN001 - Application
    d = a.model_dump(mode="json")
    d["duration_s"] = _seconds(d.get("started_at"), d.get("finished_at"))
    d["fields_completed"] = len(a.answers or {})
    d["screenshot_urls"] = _receipt_urls(a.screenshots)
    d["receipt_url"] = _receipt_urls([a.receipt_path])[0] if a.receipt_path else None
    return d


def job_detail(db, job_id: str) -> dict[str, Any] | None:  # noqa: ANN001
    rows = db._all(select(jobs).where(jobs.c.id == job_id))
    if not rows:
        return None
    r = rows[0]
    job = db._row_to_job(r).model_dump(mode="json")
    job["cancelling"] = r["status"] == JobStatus.APPLYING.value and db.cancel_requested(job_id)
    qs = db._all(select(pending_questions).where(pending_questions.c.job_id == job_id).order_by(pending_questions.c.id))
    for q in qs:
        q["options"] = json.loads(q["options"] or "[]")
    return {
        "job": job,
        "explain": explain(r),
        "applications": [app_view(a) for a in db.list_applications(job_id)],
        "transitions": db.transitions(job_id),
        "questions": qs,
        "usage": usage_for_job(db, job_id),
    }


# ------------------------------------------------------------------ pipeline

def pipeline(db) -> dict[str, Any]:  # noqa: ANN001
    counts = db.lifecycle_counts()
    # Applications currently inside an attempt report their checkpoint as their lifecycle state.
    states = [{"state": s, "count": counts.get(s, 0), "checkpoint": Lifecycle(s) in CHECKPOINTS[1:]}
              for s in LIFECYCLE_ORDER]
    edges = db._all(select(state_transitions.c.from_state, state_transitions.c.to_state, func.count().label("n"))
                    .group_by(state_transitions.c.from_state, state_transitions.c.to_state))
    return {"states": states, "edges": [e for e in edges if e["from_state"]],
            "status_map": {k.value: v.value for k, v in STATUS_LIFECYCLE.items()}}


def application_detail(db, app_id: int) -> dict[str, Any] | None:  # noqa: ANN001
    rows = db._all(select(applications).where(applications.c.id == app_id))
    if not rows:
        return None
    a = db._row_to_app(rows[0])
    detail = job_detail(db, a.job_id) or {}
    detail["application"] = app_view(a)
    # Where this attempt left things: the job's status when it is the latest attempt, else the attempt's own.
    job = detail.get("job") or {}
    latest = max((x["id"] for x in detail.get("applications", [])), default=a.id) == a.id
    st = str(job.get("status")) if latest and job.get("status") else \
        {"uncertain": "submit_uncertain", "running": "applying"}.get(a.status.value, a.status.value)
    if a.status.value == "cancelled" and st not in BATCH_ACTIVE | SENT:
        st = "cancelled"  # the job is back where it was; this attempt ended because the person cancelled it
    detail["stop"] = stop_reason(st, detail["application"], ats=a.ats,
                                 questions=sum(q["status"] == "open" for q in detail.get("questions", [])),
                                 next_attempt_at=job.get("next_attempt_at"), retry_count=job.get("retry_count") or 0)
    detail["application_transitions"] = [t for t in detail.get("transitions", []) if t["application_id"] == app_id]
    return detail


CLEARED_DRAFTS = "applications_cleared_ids"


def draft_snapshot(db) -> tuple[list[int], str]:  # noqa: ANN001
    ids = sorted(r["id"] for r in db._all(draft_rows()))
    return ids, hashlib.sha256(json.dumps(ids).encode()).hexdigest()


def draft_rows():  # noqa: ANN201
    """Only completed dry runs, never live or ambiguous attempts. New attempts reappear."""
    a = applications.c
    latest = select(func.max(a.id)).group_by(a.job_id)
    protected = select(a.job_id).where(a.status.in_(("submitted", "uncertain")))
    return (select(a.job_id, a.id).join(jobs, jobs.c.id == a.job_id)
            .where(jobs.c.status == "dry_run_ok", a.status == "dry_run_ok", a.dry_run == 1,
                   a.id.in_(latest), a.job_id.not_in(protected)))


def applications_page(db, status: list[str] | None = None, offset: int = 0, limit: int = 50,  # noqa: ANN001
                      job_status: list[str] | None = None, board: str = "") -> dict[str, Any]:
    """Application attempts, newest first. `job_status` groups by where each job stands now (Submitted, Needs
    Attention, Submission Uncertain…) and returns only each job's latest attempt."""
    A, J = applications.c, jobs.c
    q = select(A.id, A.job_id, A.status, A.started_at, A.finished_at, A.attempt, A.ats, A.error, A.dry_run,
               A.checkpoint, A.confirmation, J.company, J.title, J.location, J.remote, J.workplace,
               J.lifecycle, J.score, J.status.label("job_status")
               ).select_from(applications.outerjoin(jobs, J.id == A.job_id))
    cq = select(func.count().label("n")).select_from(applications.outerjoin(jobs, J.id == A.job_id))
    summary = {}
    if board:
        ids, snapshot = draft_snapshot(db)
        hidden = set(ids).intersection(json.loads(db.get_state(CLEARED_DRAFTS) or "[]"))
        drafts = draft_rows().subquery()
        cleared = select(drafts.c.job_id).where(drafts.c.id.in_(hidden))
        visible = A.job_id.in_(cleared) if board == "cleared" else A.job_id.not_in(cleared)
        q, cq = q.where(visible), cq.where(visible)
        auth = submit_authorizations.c
        live = select(auth.job_id).join(jobs, jobs.c.id == auth.job_id).where(
            auth.revoked_at.is_(None), jobs.c.status == "queued_auto")
        summary = {"drafts": len(ids) - len(hidden), "cleared": len(hidden),
                   "snapshot": snapshot, "authorized": [r["job_id"] for r in db._all(live)]}
    if status:
        q, cq = q.where(A.status.in_(status)), cq.where(A.status.in_(status))
    if job_status:
        latest = select(func.max(A.id)).group_by(A.job_id)
        q, cq = (q.where(J.status.in_(job_status), A.id.in_(latest)),
                 cq.where(J.status.in_(job_status), A.id.in_(latest)))
    rows = db._all(q.order_by(A.id.desc()).offset(offset).limit(min(limit, 200)))
    marked = db.cancelled_ids()
    for r in rows:
        r["cancelling"] = r["job_status"] == JobStatus.APPLYING.value and r["job_id"] in marked
        r["duration_s"] = _seconds(r["started_at"], r["finished_at"])
    return {"total": db._one(cq)["n"], "items": rows, **summary}


# ------------------------------------------------------------------ human action center

def to_confirm(q: dict, evidence: dict | None = None) -> dict[str, Any]:
    """A "Check this" question (decision 082): the answer InternPilot has, and why it wants the person to look."""
    from ..agents.resolver import CHECK, PERSONAL, categorize

    if q["reason"] != CHECK:
        return {}
    found = [a for a in ((evidence or {}).get("confidence") or {}).get("answers") or []
             if (a.get("asked_as") or a.get("question")) == q["question"] and a.get("level") in {"medium", "low"}]
    return {"proposed": q.get("answer") or "", "why": found[-1]["reasons"] if found else [],
            "sensitive": categorize(q["question"]) in PERSONAL}


def attention(db, asks: bool = False) -> dict[str, Any]:  # noqa: ANN001
    """What waits on the person. Only a step InternPilot must not or cannot do counts as an item: a CAPTCHA or other
    check, a sign-in, a submission nobody confirmed (decision 083). Open questions and failures are still listed, for
    Profile and Applications, without being called urgent. `asks`: the account wants to be asked (autonomy: ask)."""
    J = jobs.c
    cols = [J.id, J.company, J.title, J.status, J.lifecycle, J.apply_url, J.score, J.retry_count, J.next_attempt_at,
            J.ats]

    def by_status(st: str, limit: int = 100) -> list[dict]:
        out = db._all(select(*cols).where(J.status == st).order_by(J.score.desc().nulls_last(), J.id).limit(limit))
        latest = db.latest_applications([j["id"] for j in out]) if out else {}
        for j in out:
            a = latest.get(j["id"])
            j["last_application"] = app_view(a) if a else None
            j["stop"] = stop_reason(st, j["last_application"], ats=j["ats"], next_attempt_at=j["next_attempt_at"],
                                    retry_count=j["retry_count"] or 0)
        return out

    P = pending_questions.c
    qrows = db._all(select(P.id, P.job_id, P.question, P.field_type, P.options, P.reason, P.answer, P.created_at, J.company,
                           J.title, J.status).select_from(pending_questions.join(jobs, J.id == P.job_id))
                    # Only jobs actually paused on answers: a submitted, skipped or CAPTCHA-blocked job's old
                    # questions are not something to act on.
                    .where(P.status == "open", J.status == JobStatus.NEEDS_INPUT.value)
                    .order_by(J.company, P.id).limit(500))
    groups: dict[str, dict] = {}
    checked = db.latest_applications(list({q["job_id"] for q in qrows if q["reason"] == "check"}))
    for q in qrows:
        g = groups.setdefault(q["job_id"], {"job_id": q["job_id"], "company": q["company"], "title": q["title"],
                                            "status": q["status"], "questions": []})
        g["questions"].append({"id": q["id"], "question": q["question"], "field_type": q["field_type"],
                               "options": json.loads(q["options"] or "[]"), "reason": q["reason"],
                               "sensitive": q["reason"] in {"sensitive", "attestation"},
                               **to_confirm(q, checked[q["job_id"]].evidence if q["job_id"] in checked else None)})
    # Answers InternPilot wrote for the same applications (agents/writing/backlog.py), shown with the questions
    # still waiting so the person sees everything that will be typed. Never confused with their own answers.
    if groups:
        for w in db._all(select(P.id, P.job_id, P.question, P.answer).where(P.status == "written",
                                                                           P.job_id.in_(list(groups)))
                         .order_by(P.id)):
            groups[w["job_id"]].setdefault("written", []).append(
                {"id": w["id"], "question": w["question"], "answer": w["answer"], "source": "ai"})
    for g in groups.values():
        g.setdefault("written", [])
        g["stop"] = stop_reason("needs_input", questions=len(g["questions"]))
        # Waiting only on the writer (a model outage): nothing for the person to do.
        g["waiting_on_writer"] = all(q["reason"] == "writing_unavailable" for q in g["questions"])
    out: dict[str, Any] = {
        "authentication": by_status(JobStatus.NEEDS_LOGIN.value),
        "verification": by_status(JobStatus.NEEDS_HUMAN.value),
        "questions": list(groups.values()),
        "uncertain": by_status(JobStatus.SUBMIT_UNCERTAIN.value),
        "failed": by_status(JobStatus.FAILED.value),
        "retries": retries(db),
    }
    for r in out["retries"]:
        r["stop"] = stop_reason("retry_scheduled", None, ats=r["ats"], next_attempt_at=r["next_attempt_at"],
                                retry_count=r["retry_count"] or 0)
    out["counts"] = {k: (sum(len(g["questions"]) for g in v) if k == "questions" else len(v))
                     for k, v in out.items()}
    out["counts"]["sensitive"] = sum(1 for g in groups.values() for q in g["questions"] if q["sensitive"])
    # Applications waiting on the person (one per job, whatever the number of questions): the nav badge,
    # the extension badge and notifications use this.
    out["asks"] = asks
    out["counts"]["items"] = sum(len(out[k]) for k in ("authentication", "verification", "uncertain")) + (
        len(out["failed"]) + sum(not g["waiting_on_writer"] for g in groups.values()) if asks else 0)
    out["counts"]["questions"] = sum(q["reason"] != "writing_unavailable" for g in groups.values()
                                     for q in g["questions"])
    return out


def retries(db, limit: int = 100) -> list[dict]:  # noqa: ANN001
    J = jobs.c
    return db._all(select(J.id, J.company, J.title, J.status, J.lifecycle, J.apply_url, J.score, J.retry_count,
                          J.next_attempt_at, J.ats).where(J.status == JobStatus.RETRY_SCHEDULED.value)
                   .order_by(J.next_attempt_at).limit(limit))


# ------------------------------------------------------------------ monitoring

def recent_errors(db, redactor, limit: int = 30) -> list[dict]:  # noqa: ANN001
    rows = db._all(select(events).where(events.c.level.in_(("error", "warn"))).order_by(events.c.id.desc()).limit(limit))
    return [{**r, "message": redactor.text(r["message"]), "data": None} for r in rows]


# ------------------------------------------------------------------ analytics

def _hist(values: list[float] | list[int], edges: list[float] | list[int], labels: list[str]) -> list[dict]:
    out: list[dict[str, Any]] = [{"bin": lab, "count": 0} for lab in labels]
    for v in values:
        for i in range(len(edges) - 1):
            if edges[i] <= v < edges[i + 1]:
                out[i]["count"] += 1
                break
    return out


def analytics(db, usage_summary: dict) -> dict[str, Any]:  # noqa: ANN001
    A, J, U = applications.c, jobs.c, llm_usage.c
    day = func.substr(A.started_at, 1, 10)
    since = _iso(_now() - timedelta(days=60))
    per_day = db._all(select(day.label("day"), A.status, func.count().label("n")).where(A.started_at >= since)
                      .group_by(day, A.status).order_by(day))
    over_time: dict[str, dict] = {}
    for r in per_day:
        over_time.setdefault(r["day"], {"day": r["day"]})[r["status"]] = r["n"]

    applied = db._all(select(J.company, J.title, func.count(A.id).label("n")).select_from(
        applications.join(jobs, J.id == A.job_id)).group_by(J.company, J.title))
    roles: dict[str, int] = {}
    companies: dict[str, int] = {}
    for r in applied:
        roles[role_of(r["title"])] = roles.get(role_of(r["title"]), 0) + r["n"]
        companies[r["company"]] = companies.get(r["company"], 0) + r["n"]

    scored = db._all(select(J.score, J.status).where(J.score.is_not(None), J.status != "duplicate"))
    edges = list(range(0, 105, 5)) + [1000]
    labels = [f"{e}" for e in range(0, 105, 5)]
    elig = _hist([r["score"] for r in scored if r["status"] not in NOT_ELIGIBLE], edges, labels)
    rej = _hist([r["score"] for r in scored if r["status"] in NOT_ELIGIBLE], edges, labels)
    score_dist = [{"bin": e["bin"], "eligible": e["count"], "ineligible": r["count"]} for e, r in zip(elig, rej, strict=True)]

    outcomes = {r["status"]: r["n"] for r in db._all(select(A.status, func.count().label("n"))
                                                      .where(A.status != "cancelled").group_by(A.status))}
    finished = db._all(select(A.started_at, A.finished_at, A.ats, A.status).where(A.finished_at.is_not(None),
                                                                                       A.status != "cancelled")
                       .order_by(A.id.desc()).limit(2000))
    durs = [(r, _seconds(r["started_at"], r["finished_at"])) for r in finished]
    dedges = [0, 15, 30, 60, 120, 300, 900, 1e9]
    dlabels = ["<15s", "15–30s", "30–60s", "1–2m", "2–5m", "5–15m", ">15m"]
    completion = _hist([d for _, d in durs if d is not None], dedges, dlabels)

    platforms: dict[str, dict] = {}
    for r, d in durs:
        p = platforms.setdefault(r["ats"] or "unknown", {"platform": r["ats"] or "unknown", "attempts": 0, "ok": 0,
                                                          "needs_you": 0, "failed": 0, "_d": []})
        p["attempts"] += 1
        if r["status"] in {"submitted", "dry_run_ok"}:
            p["ok"] += 1
        elif r["status"] in {"needs_input", "needs_human", "needs_login", "uncertain"}:
            p["needs_you"] += 1
        elif r["status"] in {"failed", "expired"}:
            p["failed"] += 1
        if d is not None:
            p["_d"].append(d)
    for p in platforms.values():
        ds = p.pop("_d")
        p["avg_s"] = round(sum(ds) / len(ds), 1) if ds else None
        p["success_rate"] = round(p["ok"] / p["attempts"], 3) if p["attempts"] else None

    uday = func.substr(U.ts, 1, 10)
    spend = db._all(select(uday.label("day"), func.coalesce(func.sum(U.cost_usd), 0).label("usd"),
                           func.count().label("calls"), func.coalesce(func.sum(U.input_tokens), 0).label("input"),
                           func.coalesce(func.sum(U.output_tokens), 0).label("output"))
                    .group_by(uday).order_by(uday))
    for r in spend:
        r["usd"] = round(float(r["usd"]), 5)
        r["input"], r["output"] = int(r["input"]), int(r["output"])

    return {
        "applications_over_time": list(over_time.values()),
        "by_role": [{"role": k, "count": v} for k, v in sorted(roles.items(), key=lambda x: -x[1])],
        "by_company": [{"company": k, "count": v} for k, v in sorted(companies.items(), key=lambda x: -x[1])[:15]],
        "score_distribution": score_dist,
        "outcomes": [{"status": k, "count": v} for k, v in sorted(outcomes.items(), key=lambda x: -x[1])],
        "completion_times": completion,
        "spend_over_time": spend,
        "tokens_by_model": [{"model": m, **v} for m, v in usage_summary.get("by_model", {}).items()],
        "cache": {"hit_rate": usage_summary.get("cache_hit_rate", 0.0),
                  "by_purpose": [{"purpose": p, **v} for p, v in usage_summary.get("by_purpose", {}).items()]},
        "by_platform": sorted(platforms.values(), key=lambda p: -p["attempts"]),
        "concurrency_benchmarks": concurrency_benchmarks(),
    }


def concurrency_benchmarks() -> list[dict]:
    """Measured sequential vs concurrent runs (scripts/benchmark.py output; simulated portals, 300 ms latency)."""
    out = []
    for label, name in [("baseline-sequential", "Sequential (Phase 0)"), ("phase1-async-w1", "Async, 1 worker"),
                        ("phase1-async-w4", "Async, 4 workers"), ("phase1-async-w8", "Async, 8 workers")]:
        p = ROOT / "docs" / "benchmarks" / f"{label}.json"
        if not p.exists():
            continue
        d = json.loads(p.read_text())
        out.append({"run": name, "label": label, "jobs": d.get("jobs"), "wall_s": d.get("apply_wall_s"),
                    "apps_per_hour": d.get("apps_per_hour"), "peak_rss_mb": d.get("peak_rss_mb")})
    return out



# ------------------------------------------------------------------ autonomy metrics (internal)

def autonomy(db, since: str | None = None) -> dict[str, Any]:  # noqa: ANN001
    """How application questions were resolved, from the question log. One row per field per attempt; a field
    seen again on a re-attempt of the same application counts once (its latest resolution)."""
    from ..agents.resolver import COMPANY_SCOPED

    rows = db.question_log_rows(since)
    latest: dict[tuple, dict] = {}
    for r in rows:
        latest[(r["application_id"], r["qkey"], r["field_type"])] = r
    items = sorted(latest.values(), key=lambda r: r["id"])
    stages = ("memory", "profile", "rag", "llm", "blank", "human")
    by_stage = {s: 0 for s in stages}
    for r in items:
        by_stage[r["stage"]] = by_stage.get(r["stage"], 0) + 1
    # Sent to you although you had already answered it (a verified answer saved before this question was met):
    # something the agent should have remembered. Separately, questions sent to you on several applications,
    # which the questionnaire merges into one ask.
    from ..db import qkey as _qkey

    verified: dict[str, str] = {}
    for k in db.kb_all():
        if k.get("verified_at"):
            key = _qkey(k["question"]) if (k.get("scope") or "general") == "general" else k["qkey"]
            verified[key] = min(verified.get(key, k["verified_at"]), k["verified_at"])
    repeated = []
    seen_jobs: dict[str, set] = {}
    for r in items:
        if r["stage"] != "human":
            continue
        seen_jobs.setdefault(r["qkey"], set()).add(r["job_id"])
        when = verified.get(r["qkey"])
        if when is not None and when <= r["ts"] and (r["category"] or "") not in COMPANY_SCOPED:
            repeated.append(r["question"][:120])
    multi = sum(1 for js in seen_jobs.values() if len(js) > 1)
    apps: dict[int, dict] = {}
    for r in items:
        a = apps.setdefault(r["application_id"], {"job_id": r["job_id"], "human": 0, "fields": 0})
        a["fields"] += 1
        a["human"] += r["stage"] == "human"
    status = {}
    if apps:
        A = applications.c
        for row in db._all(select(A.id, A.status).where(A.id.in_(list(apps)))):
            status[row["id"]] = row["status"]
    done = {"dry_run_ok", "submitted"}
    completed_clean = sum(1 for i, a in apps.items() if status.get(i) in done and a["human"] == 0)
    blocked_external = sum(1 for i in apps if status.get(i) in {"needs_human", "needs_login"})
    top: dict[tuple, dict] = {}
    for r in items:
        if r["stage"] == "human":
            t = top.setdefault((r["category"], r["qkey"]), {"category": r["category"], "question": r["question"][:160],
                                                            "count": 0, "detail": r["detail"]})
            t["count"] += 1
    total = len(items)
    answered = total - by_stage.get("human", 0) - by_stage.get("blank", 0)
    return {
        "since": since,
        "questions_total": total,
        "resolved": {"deterministic": by_stage["profile"], "memory": by_stage["memory"], "rag": by_stage["rag"],
                     "llm": by_stage["llm"]},
        "answered": answered,
        "left_blank_optional": by_stage["blank"],
        "needed_human": by_stage["human"],
        "human_rate": round(by_stage["human"] / total, 4) if total else None,
        "repeated_should_have_remembered": len(repeated),
        "repeated_examples": repeated[:10],
        "asked_on_several_applications": multi,
        "applications_seen": len(apps),
        "applications_completed_without_human": completed_clean,
        "applications_blocked_by_external_verification": blocked_external,
        "top_escalations": sorted(top.values(), key=lambda t: -t["count"])[:15],
    }


def questionnaire(db, resolver) -> list[dict[str, Any]]:  # noqa: ANN001
    """Open questions across every paused application, merged into one list where the same question (any
    wording, same category, same reuse scope) appears once. Answering any item answers its whole group."""
    from ..agents.resolver import Question, scope_for

    P, J = pending_questions.c, jobs.c
    rows = db._all(select(P.id, P.job_id, P.question, P.field_type, P.options, P.reason, P.answer, J.company)
                   .select_from(pending_questions.join(jobs, J.id == P.job_id))
                   .where(P.status == "open", J.status == JobStatus.NEEDS_INPUT.value).order_by(P.id))
    groups: list[dict[str, Any]] = []
    for r in rows:
        q = Question(r["question"], r["field_type"], json.loads(r["options"] or "[]"))
        scope = scope_for(q.category, r["company"] or "", question=r["question"])
        home = next((g for g in groups if g["category"] == q.category and g["scope"] == scope
                     and g.get("proposed") == to_confirm(r).get("proposed")
                     and resolver.same_group(q, g["_q"], r["reason"], g["reason"])), None)
        if home is None:
            home = {"_q": q, "id": r["id"], "question": r["question"], "field_type": r["field_type"],
                    "options": q.options, "reason": r["reason"], "category": q.category, "scope": scope,
                    "count": 0, "companies": [], "job_ids": [], "question_ids": [], **to_confirm(r)}
            groups.append(home)
        home["count"] += 1
        home["question_ids"].append(r["id"])
        if r["job_id"] not in home["job_ids"]:
            home["job_ids"].append(r["job_id"])
        if r["company"] not in home["companies"]:
            home["companies"].append(r["company"])
    for g in groups:
        g.pop("_q")
    return sorted(groups, key=lambda g: (-len(g["job_ids"]), g["category"]))

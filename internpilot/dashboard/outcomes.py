"""The recruiting feedback loop: what happened after applications went out, and what made a difference.

Everything is counted per job (a job applied to twice counts once) from the person's own database: submitted
applications, the employer emails matched to them (internpilot/mail), and outreach messages sent. Rates carry their
denominators, and a group with fewer than MIN_N applications is marked `thin` so nobody reads a pattern into noise.
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime
from typing import Any

from sqlalchemy import select

from ..schema import applications, emails, jobs, outreach_messages

MIN_N = 10
RESPONSE = ("interview", "assessment", "recruiter_response", "rejection", "status_update", "offer")
POSITIVE = ("interview", "assessment", "offer")


def _t(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _rates(group: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(group)
    resp = sum(1 for g in group if g["responded"])
    pos = sum(1 for g in group if g["positive"])
    return {"applications": n, "responses": resp, "interviews": pos,
            "response_rate": round(resp / n, 3) if n else None, "interview_rate": round(pos / n, 3) if n else None,
            "thin": n < MIN_N}


def funnel(db: Any) -> dict[str, Any]:  # noqa: C901 - one pass over the person's own records
    A, J, E, M = applications.c, jobs.c, emails.c, outreach_messages.c
    subs = db._all(select(A.job_id, A.finished_at, A.evidence, A.ats, J.score, J.discovered_at, J.company)
                   .select_from(applications.join(jobs, J.id == A.job_id))
                   .where(A.status == "submitted").order_by(A.id))
    per_job: dict[str, dict[str, Any]] = {}
    for r in subs:   # the first submission of each job
        per_job.setdefault(r["job_id"], dict(r))
    mail = db._all(select(E.job_id, E.kind, E.received_at, E.company).where(E.kind.in_(RESPONSE), E.dismissed == 0))
    kinds: dict[str, set[str]] = {}
    first_reply: dict[str, datetime] = {}
    for m in mail:
        if m["job_id"]:
            kinds.setdefault(m["job_id"], set()).add(m["kind"])
            t = _t(m["received_at"])
            if t and (m["job_id"] not in first_reply or t < first_reply[m["job_id"]]):
                first_reply[m["job_id"]] = t
    rows = []
    latency, reply_days = [], []
    for jid, r in per_job.items():
        k = kinds.get(jid, set())
        ev = json.loads(r["evidence"] or "{}") if isinstance(r["evidence"], str) else (r["evidence"] or {})
        res = ev.get("resume") or {}
        sent, found = _t(r["finished_at"]), _t(r["discovered_at"])
        if sent and found and sent >= found:
            latency.append((sent - found).total_seconds() / 3600)
        if sent and jid in first_reply and first_reply[jid] >= sent:
            reply_days.append((first_reply[jid] - sent).total_seconds() / 86400)
        rows.append({"job_id": jid, "responded": bool(k), "positive": bool(k & set(POSITIVE)),
                     "offer": "offer" in k, "rejected": "rejection" in k, "score": r["score"],
                     "tailored": bool(res.get("tailored")), "resume": (res.get("sha256") or "")[:12],
                     "platform": r["ats"] or "unknown"})
    total = _rates(rows)
    total["offers"] = sum(1 for g in rows if g["offer"])
    total["rejections"] = sum(1 for g in rows if g["rejected"])

    def by(key: Any, label: str) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for g in rows:
            groups.setdefault(str(key(g)), []).append(g)
        return sorted(({label: k, **_rates(v)} for k, v in groups.items()), key=lambda x: -x["applications"])

    def band(g: dict[str, Any]) -> str:
        s = g["score"]
        return "unscored" if s is None else "80+" if s >= 80 else "70-79" if s >= 70 else "60-69" if s >= 60 \
            else "under 60"

    # Recruiter outreach: companies messaged, and those whose recruiters wrote back afterwards.
    sent = db._all(select(M.company, M.sent_at).where(M.sent_at.is_not(None)))
    first_sent: dict[str, datetime] = {}
    for s in sent:
        t = _t(s["sent_at"])
        key = (s["company"] or "").strip().lower()
        if t and key and (key not in first_sent or t < first_sent[key]):
            first_sent[key] = t
    replied = {(m["company"] or "").strip().lower() for m in mail
               if m["kind"] in ("recruiter_response", "interview", "assessment") and m["company"]
               and (m["company"] or "").strip().lower() in first_sent
               and (_t(m["received_at"]) or datetime.min) >= first_sent[(m["company"] or "").strip().lower()]}
    out_n = len(first_sent)
    return {
        "totals": total,
        "by_resume": by(lambda g: "tailored" if g["tailored"] else "uploaded", "resume"),
        "by_resume_version": [x for x in by(lambda g: g["resume"] or "unknown", "version") if x["version"] != "unknown"],
        "by_score": by(band, "band"),
        "by_platform": by(lambda g: g["platform"], "platform"),
        "outreach": {"companies_messaged": out_n, "replied": len(replied),
                     "reply_rate": round(len(replied) / out_n, 3) if out_n else None, "thin": out_n < MIN_N},
        "latency_hours": {"median": round(statistics.median(latency), 1) if latency else None, "n": len(latency)},
        "days_to_first_reply": {"median": round(statistics.median(reply_days), 1) if reply_days else None,
                                "n": len(reply_days)},
        "min_n": MIN_N,
    }

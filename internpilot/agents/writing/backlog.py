"""Written questions already waiting in Needs Attention: answer the ones verified facts can answer.

Run by the agent every cycle (Supervisor.run_cycle) and by recovery (`internpilot recover`, the dashboard's "Pick
up where it stopped"). For each open paragraph question on a paused application:

* the writing pipeline produces an answer that passes its checks -> the question is closed as ``written``
  (never ``answered``: it is not the person's answer and never becomes verified memory), with the text and its
  provenance in the event log. The application form types the same cached text when it runs again;
* only the person can answer it -> its reason is set (personal story, employer AI rule, missing fact);
* the model is unavailable -> its reason becomes ``writing_unavailable``: the person is not asked for facts the
  system already has, and the next cycle tries again.

An application whose every open question was written here goes back to the queue **as a dry run** with any Submit
authorization withdrawn (agents/recovery_review._requeue_dry_run): it fills the form, AI-written answers included,
and stops at Submit until the person presses Apply again. Nothing here submits, and a role with any submit intent
or an unconfirmed submission is left alone.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select, update

from ...models import JobStatus
from ...schema import pending_questions
from .pipeline import pending_reason

STATE_KEY = "essay_backlog"   # question id -> profile fingerprint of the last attempt that needed the person
WRITTEN = "written"
TEXT_KINDS = {"textarea"}


def _is_written_question(row: dict[str, Any]) -> bool:
    from ..resolver import categorize

    fact_like = {"education", "contact", "availability", "work_auth", "location", "languages", "clearance",
                 "credentials", "eeo", "employment_history", "heard_about", "referral", "compensation", "relatives",
                 "legal_attestation", "privacy_ack", "background", "criminal", "offers", "accommodation",
                 "employer_disclosure", "gpa"}
    if row["reason"] in {"attestation", "sensitive", "upload", "check"} or json.loads(row["options"] or "[]"):
        return False
    cat = categorize(row["question"] or "")
    if row["field_type"] in TEXT_KINDS:
        return cat not in fact_like
    return row["field_type"] in {"text", "input"} and cat == "motivation"


def sweep(db, responses, *, limit: int = 8, apply: bool = True, allow_model: bool = True) -> dict[str, int]:  # noqa: ANN001
    """Write what can be written. Returns counts; with apply=False nothing is changed (a preview)."""
    from ..recovery_review import Step, _requeue_dry_run, withdraw_authorization

    out = {"written": 0, "person": 0, "unavailable": 0, "resumed": 0, "checked": 0}
    rows = db._all(select(pending_questions).where(pending_questions.c.status == "open")
                   .order_by(pending_questions.c.id))
    fp = getattr(responses.pa, "fingerprint", "")
    try:
        seen: dict[str, str] = json.loads(db.get_state(STATE_KEY) or "{}")
    except ValueError:
        seen = {}
    by_job: dict[str, list[dict]] = {}
    for r in rows:
        by_job.setdefault(r["job_id"], []).append(r)
    written: dict[str, list[tuple[int, str, dict]]] = {}
    for job_id, qs in by_job.items():
        job = db.get_job(job_id)
        if job is None or job.status != JobStatus.NEEDS_INPUT:
            continue
        for r in qs:
            if out["checked"] >= limit:
                break
            if not _is_written_question(r) or seen.get(str(r["id"])) == fp:
                continue
            out["checked"] += 1
            d = responses.write(r["question"], job, allow_model=allow_model)
            if d.ok and d.source != "saved":
                written.setdefault(job_id, []).append((r["id"], d.text, {"kind": d.kind, "source": d.source,
                                                                          "quality": d.quality.get("overall")}))
                continue
            reason = pending_reason(d)
            out["unavailable" if reason == "writing_unavailable" else "person"] += 1
            if apply:
                db._exec(update(pending_questions).where(pending_questions.c.id == r["id"],
                                                         pending_questions.c.status == "open")
                         .values(reason=reason if r["reason"] in {"unknown", "writing_unavailable", "personal_story",
                                                                  "ai_restricted"} else r["reason"]))
                if reason != "writing_unavailable":
                    seen[str(r["id"])] = fp   # deterministic until the profile changes: do not ask again
    if not apply:
        out["written"] = sum(len(v) for v in written.values())
        return out
    for job_id, answers in written.items():
        job = db.get_job(job_id)
        if job is None:
            continue
        ids = [a[0] for a in answers]
        left = [r for r in by_job[job_id] if r["id"] not in ids]
        if not left:
            step = Step(job_id, job.company, job.title, job.status.value, "recheck_dry_run",
                        "Every open question was a written answer InternPilot could write from your verified facts. "
                        "Re-checked as a dry run (filled, stopped at Submit).", ids)
            if not _requeue_dry_run(db, step):
                continue   # it moved, or a submit happened or may have: never re-run it
            out["resumed"] += 1
        else:
            # Other questions still wait on the person. When they answer, the job resumes, so it must resume as a
            # dry run: the AI-written answers here have not been approved for a live Submit.
            withdraw_authorization(db, job_id, "AI-written answers will be typed; press Apply to authorize again")
        for qid, text, meta in answers:
            db._exec(update(pending_questions).where(pending_questions.c.id == qid,
                                                     pending_questions.c.status == "open")
                     .values(status=WRITTEN, answer=text))
            out["written"] += 1
            db.log(f"Wrote an AI answer from your verified facts for {job.company}", "writing", job_id=job_id,
                   data={"question_id": qid, **meta})
    db.set_state(STATE_KEY, json.dumps(seen))
    if out["written"]:
        db.log(f"Answered {out['written']} written question(s) from your verified facts (labelled as written by AI);"
               f" {out['resumed']} application(s) re-checked as dry runs", "writing", data=out)
    return out

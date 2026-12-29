"""Safe recovery of stale application records: applications that failed or paused under older code.

`plan()` reads the database and decides, per job, one of:

* ``recheck_dry_run`` - nothing was ever submitted (no submit intent of any kind for the role) and the stop is one
  newer code handles (an old "no application form found" that was really a portal's temporary refusal, retries
  used up on temporary errors, or a pause whose questions are all answerable from verified facts now). The job goes
  back to the queue **as a dry run**: any old Auto Submit authorization is withdrawn first, so the most it can do
  is fill the form and stop at Submit. Submitting it takes a new Apply click.
* ``resolve_from_profile`` - some of a paused job's open questions are answerable from verified facts now: those
  are closed; the rest stay with the person.
* ``dismiss_stale_questions`` - open questions on a job that is no longer waiting for answers (submitted, skipped,
  re-queued...): they can't be acted on, so they are closed.
* ``person`` - only the person can resolve it: an unconfirmed submission (never retried automatically), a
  verification step, a sign-in, or a submit intent of any kind on the role.
* ``keep`` - nothing to do.

`execute()` runs the plan (only when asked: `internpilot recover --apply`, or the dashboard's recovery endpoint).
Nothing here submits, types a code, or answers a question with an inference: closing a question only means the
next attempt will answer it from facts the person already confirmed, and the form is re-read when it does.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import select, update

from ..db import _iso
from ..models import JobStatus, utcnow
from ..schema import applications, jobs, pending_questions, submit_authorizations, submit_intents
from .resolver import CHECK, NEVER_LLM, Question

# Before 6010d16 Ashby's "Application submission is unavailable at this time" was recorded as a missing form.
LEGACY_NO_FORM = re.compile(r"^\s*no application form found\s*$", re.I)
WAITING = {JobStatus.NEEDS_INPUT.value}
ACTIONS = ("recheck_dry_run", "resolve_from_profile", "dismiss_stale_questions", "person", "keep")


@dataclass
class Step:
    job_id: str
    company: str
    title: str
    status: str
    action: str
    why: str
    questions_closed: list[int] = field(default_factory=list)
    questions_left: int = 0
    ai_written: bool = False     # some closed questions will be typed as AI-written answers

    def view(self) -> dict[str, Any]:
        return asdict(self)


AI_WRITTEN = "AI-written answer from verified facts"


def withdraw_authorization(db, job_id: str, reason: str) -> int:  # noqa: ANN001
    """Revoke a job's live submit authorization: an answer the person has not seen (written by AI) will be typed,
    so the next run is a dry run until they press Apply again."""
    with db._tx() as conn:
        return conn.execute(update(submit_authorizations).where(submit_authorizations.c.job_id == job_id,
                                                                submit_authorizations.c.revoked_at.is_(None))
                            .values(revoked_at=_iso(utcnow()), revoked_reason=reason[:200])).rowcount


def answerable_now(c, question: str, field_type: str, options: list[str], company: str,  # noqa: ANN001
                   reason: str = "", job=None) -> str | None:  # noqa: ANN001
    """Where a paused question's answer would come from today (verified memory, profile rules, résumé skills), or
    None if it still needs the person. Deterministic: no model, no browser. `reason` is why it was asked: a
    question stored as sensitive or an attestation is settled only by the person's own saved answer."""
    if reason == CHECK:
        return None  # InternPilot already had an answer and was not sure of it: only the person settles that
    res, pa = c.application.resolver, c.profile
    q = Question(question, field_type, list(options or []), True)
    if res.memory(q, company):
        return "saved answer"
    cls = c.responses.classify(question)
    if q.category in NEVER_LLM or cls in {"sensitive", "attestation"} or reason in {"sensitive", "attestation"}:
        return _settled(c, q, company, job)  # only the person's saved answer settles these, or decision 083
    from .writing.backlog import _is_written_question

    if _is_written_question({"question": question, "field_type": field_type, "reason": reason,
                             "options": json.dumps(options or [])}):
        # A keyword rule never settles a paragraph question; the grounded writer does, labelled as written by AI.
        # The plan is a preview, so no model call here: the application writes the final text when it runs.
        if job is not None and c.responses.write(question, job, allow_model=False, preview=True).ok:
            return AI_WRITTEN
        return _settled(c, q, company, job)
    ans = pa.answer(question, field_type, company, use_kb=False)
    if ans is not None and ans.value not in ("", None) and res.plausible(q, ans):
        return "profile"
    acad = res.academic(q)
    if acad is not None and acad.stage in {"profile", "memory"} and acad.answer is not None:
        return "profile"
    if cls == "experience_yn" and c.responses.experience_yes_no(question):
        return "résumé skills"
    return _settled(c, q, company, job)


def _settled(c, q: Question, company: str, job=None) -> str | None:  # noqa: ANN001
    """What InternPilot settles instead of asking (agents/autonomy.py), when the account lets it."""
    from . import autonomy

    settings = getattr(c, "settings", None)
    if settings is None or settings.application.autonomy != "full":
        return None
    got = autonomy.settle(q, c.profile, c.db, company, getattr(job, "title", "") or "",
                          getattr(job, "description", "") or "", settings.targets)
    return "profile" if got is not None else None


RECHECK_KEY = "autonomy_recheck"   # job id -> "<rules version>:<profile fingerprint>" of its last automatic re-check


def recheck_paused(db, agent, *, limit: int = 40) -> int:  # noqa: ANN001
    """Applications paused on questions InternPilot would no longer ask (decision 083) go back in the queue, as dry
    runs with any Submit authorization withdrawn: the form is read again and answered, and stops at Submit until the
    person presses Apply. `agent` is the ApplicationAgent. Each is re-checked once per version of the rules, and
    again after a profile change; a question only the person can answer is asked again and stays."""
    from . import autonomy

    cfg = agent.s
    if cfg.application.autonomy != "full":
        return 0
    try:
        seen: dict[str, str] = json.loads(db.get_state(RECHECK_KEY) or "{}")
    except ValueError:
        seen = {}
    version = f"{autonomy.VERSION}:{getattr(agent.pa, 'fingerprint', '')}"
    J, P = jobs.c, pending_questions.c
    waiting = db._all(select(J.id, J.company, J.title, J.status).where(J.status == JobStatus.NEEDS_INPUT.value,
                                                                     J.closed_at.is_(None))
                      .order_by(J.score.desc().nulls_last(), J.id))
    keep = {r["id"]: seen[r["id"]] for r in waiting if r["id"] in seen}
    n = 0
    for r in waiting:
        if n >= limit:
            break
        if keep.get(r["id"]) == version:
            continue
        qs = db._all(select(P.question, P.field_type, P.options, P.reason).where(P.job_id == r["id"], P.status == "open"))
        mine = [q for q in qs if q["reason"] in {"upload", "ai_restricted"} or autonomy.person_only(
            Question(q["question"], q["field_type"], json.loads(q["options"] or "[]"), True), agent.pa)]
        if not qs or len(mine) == len(qs):
            continue    # nothing here that a second look would settle
        step = Step(r["id"], r["company"] or "", r["title"] or "", r["status"], "recheck_dry_run",
                    "InternPilot can answer what it was paused on now. Re-checked as a dry run (filled, stopped at "
                    "Submit).")
        if _requeue_dry_run(db, step):
            keep[r["id"]] = version
            n += 1
    if n or keep != seen:
        db.set_state(RECHECK_KEY, json.dumps(keep))
    if n:
        db.log(f"Re-checking {n} paused application(s) as dry runs: their questions can be answered from your profile now",
               "recovery", data={"rechecked": n})
    return n


def _intents(db, job_ids: list[str]) -> dict[str, set[str]]:  # noqa: ANN001
    out: dict[str, set[str]] = {}
    for i in range(0, len(job_ids), 500):
        for r in db._all(select(submit_intents.c.job_id, submit_intents.c.state)
                         .where(submit_intents.c.job_id.in_(job_ids[i:i + 500]))):
            out.setdefault(r["job_id"], set()).add(r["state"])
    return out


def plan(c) -> list[Step]:  # noqa: ANN001
    db = c.db
    J, A, P = jobs.c, applications.c, pending_questions.c
    # Jobs worth a look: waiting on the person, failed, or carrying a legacy failure / open questions.
    rows = db._all(select(J.id, J.company, J.title, J.status, J.ats, J.retry_count))
    by_id = {r["id"]: r for r in rows}
    apps = db._all(select(A.id, A.job_id, A.status, A.error).order_by(A.id))
    last: dict[str, dict] = {}
    for a in apps:
        last[a["job_id"]] = a
    openq: dict[str, list[dict]] = {}
    for q in db._all(select(P.id, P.job_id, P.question, P.field_type, P.options, P.reason).where(P.status == "open")
                     .order_by(P.id)):
        openq.setdefault(q["job_id"], []).append(q)
    interesting = {jid for jid, r in by_id.items()
                   if r["status"] in {"needs_input", "needs_human", "needs_login", "failed", "submit_uncertain"}}
    interesting |= {jid for jid, a in last.items() if a["status"] == "failed" and LEGACY_NO_FORM.match(a["error"] or "")
                    and jid in by_id}
    interesting |= {jid for jid in openq if jid in by_id}
    intents = _intents(db, sorted(interesting))
    steps: list[Step] = []
    for jid in sorted(interesting, key=lambda j: (by_id[j]["company"] or "", j)):
        j = by_id[jid]
        st, a, qs = j["status"], last.get(jid), openq.get(jid, [])
        base = dict(job_id=jid, company=j["company"] or "", title=j["title"] or "", status=st)
        err = (a or {}).get("error") or ""
        if st in {"submitted", "submit_uncertain"} or intents.get(jid, set()) - {"not_submitted"}:
            if qs and st not in WAITING:
                steps.append(Step(**base, action="dismiss_stale_questions", questions_closed=[q["id"] for q in qs],
                                  why="Old open questions on an application that is no longer waiting for answers."))
            if st == "submit_uncertain":
                steps.append(Step(**base, action="person", why="Submit was clicked and nothing confirmed it: only you "
                                  "can say whether it went through. Never retried automatically."))
            elif st != "submitted":
                steps.append(Step(**base, action="person", why="A submit was started for this role before, so it is "
                                  "left for you to check rather than re-run."))
            continue
        if st == "needs_input":
            closed, left, ai = [], 0, False
            for q in qs:
                source = answerable_now(c, q["question"], q["field_type"], json.loads(q["options"] or "[]"),
                                        j["company"], q["reason"] or "", job=db.get_job(jid))
                if source:
                    closed.append(q["id"])
                    ai = ai or source == AI_WRITTEN
                else:
                    left += 1
            if qs and not left:
                steps.append(Step(**base, action="recheck_dry_run", questions_closed=closed, why=(
                    f"All {len(closed)} open question(s) are answerable from your verified profile and saved answers "
                    "now. Re-checked as a dry run (filled, stopped at Submit).")))
            elif closed:
                steps.append(Step(**base, action="resolve_from_profile", questions_closed=closed, questions_left=left,
                                  ai_written=ai,
                                  why=f"{len(closed)} of {len(qs)} open questions are answerable from verified facts "
                                      f"now; {left} still need you."))
            else:
                steps.append(Step(**base, action="person", questions_left=left,
                                  why=f"{left or 'Its'} open question(s) still need your answer."))
            continue
        if qs and st not in WAITING:
            steps.append(Step(**base, action="dismiss_stale_questions", questions_closed=[q["id"] for q in qs],
                              why="Old open questions on an application that is no longer waiting for answers."))
            # fall through: the job itself may also need recovery
        if a and a["status"] == "failed" and LEGACY_NO_FORM.match(err) and st in {"failed", "queued_review", "new"}:
            steps.append(Step(**base, action="recheck_dry_run", why=(
                "An earlier version read the portal's temporary “try again later” page as a missing form "
                "(fixed in 6010d16). Nothing was submitted. Re-checked as a dry run.")))
        elif st == "failed" and a and ("dead letter" in err or err.startswith("transient")):
            steps.append(Step(**base, action="recheck_dry_run", why=(
                "It stopped after repeated temporary errors. Nothing was submitted. Re-checked as a dry run.")))
        elif st == "failed":
            steps.append(Step(**base, action="person", why=f"Failed: {err[:160] or 'no details'}. Retry or skip it."))
        elif st in {"needs_human", "needs_login"}:
            steps.append(Step(**base, action="person", why=(
                "Needs a sign-in on the portal." if st == "needs_login" else
                "Needs a human check (CAPTCHA, emailed code or your review) that InternPilot never does for you.")))
    return steps



def _requeue_dry_run(db, s: Step) -> bool:  # noqa: ANN001
    """Back to the queue as a dry run, in one transaction and only from the status the plan saw: a worker that
    claimed the job meanwhile, or a submit intent or confirmed submission for the role, makes this a no-op."""
    if s.status in {"submitted", "submit_uncertain", "applying", "queued_auto"}:
        return False
    job = db.get_job(s.job_id)
    if job is None:
        return False
    with db._tx() as conn:
        if conn.execute(select(submit_intents.c.application_id).where(submit_intents.c.job_id == s.job_id,
                                                          submit_intents.c.state != "not_submitted")).first():
            return False
        if db.already_submitted(job, conn=conn):
            return False
        if not db._move(conn, s.job_id, JobStatus.QUEUED_AUTO, "recovery", f"recovery: {s.why[:200]}",
                        where_status=(s.status,)):
            return False
        conn.execute(update(jobs).where(jobs.c.id == s.job_id).values(next_attempt_at=None))
        conn.execute(update(submit_authorizations).where(submit_authorizations.c.job_id == s.job_id,
                                                         submit_authorizations.c.revoked_at.is_(None))
                     .values(revoked_at=_iso(utcnow()),
                             revoked_reason="recovery: re-checked as a dry run; press Apply to authorize again"))
    return True

def execute(c, steps: list[Step]) -> dict[str, int]:  # noqa: ANN001
    """Run a plan. Requeues only as dry runs (authorizations withdrawn first) and never touches a job with a
    submit intent or an unconfirmed submission (re-checked here, at execution time)."""
    db = c.db
    out = {a: 0 for a in ACTIONS}
    now = utcnow()
    # Paragraph questions the writer can answer now (with the model), before the plan's own steps.
    if hasattr(c, "responses") and hasattr(c.responses, "write"):
        from .writing.backlog import sweep

        try:
            out["written"] = sweep(db, c.responses)["written"]
        except Exception as e:  # noqa: BLE001 - recovery of everything else must still run
            db.log(f"Written-answer sweep error: {type(e).__name__}: {e}", "writing", "error")
    for s in steps:
        if s.action not in {"recheck_dry_run", "resolve_from_profile", "dismiss_stale_questions"}:
            continue  # "person" steps are the student's; nothing here acts on them
        if s.action == "recheck_dry_run" and not _requeue_dry_run(db, s):
            continue  # it moved since the plan, or a submit happened or may have: never re-run it
        if s.action == "resolve_from_profile" and s.ai_written:
            withdraw_authorization(db, s.job_id, "recovery: AI-written answers will be typed; press Apply to "
                                                 "authorize again")
        if s.questions_closed:
            db._exec(update(pending_questions).where(pending_questions.c.id.in_(s.questions_closed),
                                                     pending_questions.c.status == "open")
                     .values(status="dismissed"))
        if s.action == "recheck_dry_run":
            db.log(f"Recovery: {s.company} re-checked as a dry run ({s.why[:120]})", "recovery", job_id=s.job_id,
                   data={"at": now.isoformat()})
        out[s.action] += 1
    return out


def refresh_missing_choices(db, *, apply: bool = False) -> int:  # noqa: ANN001
    """Operator-requested, one-time refresh of incomplete dry runs. Leave open questions intact until re-read."""
    from ..schema import state_transitions

    if db.get_state("mode") != "running":
        return 0
    reason = "refresh missing dropdown choices"
    j, p, a, t = jobs.c, pending_questions.c, applications.c, state_transitions.c
    candidates = select(j.id).where(
        j.status == "needs_input", j.closed_at.is_(None),
        j.id.in_(select(p.job_id).where(p.status == "open", p.field_type == "combobox", p.options == "[]")),
        j.id.in_(select(a.job_id).where(a.dry_run == 1, a.status == "needs_input")),
        ~select(a.id).where(a.job_id == j.id, (a.dry_run != 1) | a.status.in_(
            ("running", "uncertain", "submitted", "needs_human", "needs_login"))).exists(),
        ~select(t.id).where(t.job_id == j.id, t.reason == reason).exists(),
        ~select(submit_intents.c.job_id).where(submit_intents.c.job_id == j.id).exists(),
        ~select(submit_authorizations.c.job_id).where(submit_authorizations.c.job_id == j.id).exists())
    count = 0
    for row in db._all(candidates):
        job = db.get_job(row["id"])
        if not job:
            continue
        with db._tx() as conn:
            if not conn.execute(candidates.where(j.id == job.id)).first() or db.already_submitted(job, conn=conn):
                continue
            if not apply or db._move(conn, job.id, JobStatus.QUEUED_AUTO, "recovery", reason,
                                     where_status=("needs_input",)):
                count += 1
    return count

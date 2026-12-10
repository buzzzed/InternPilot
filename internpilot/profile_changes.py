"""What a profile change invalidates, and when.

Edits on the My Profile page save as you type. Generated answers written from the old facts are cleared at once
(cheap), but re-scoring thousands of postings is not, so it is requested and run by the agent once edits have been
quiet for a minute. Postings keep their current status and score until the new score lands.
"""
from __future__ import annotations

import time

from sqlalchemy import delete

from .models import JobStatus
from .schema import answer_cache, llm_cache

RESCORE_KEY = "rescore_requested_at"
QUIET_SECONDS = 60
# Sections that change who matches what; the rest (contact details, writing, self-identification) never re-score.
RESCORE_SECTIONS = frozenset({"education", "experience", "projects", "skills", "interests", "summary", "preferences",
                              "certifications", "achievements", "work_authorization"})
RESCORE_STATUSES = (JobStatus.QUEUED_AUTO, JobStatus.QUEUED_REVIEW, JobStatus.SKIPPED, JobStatus.REJECTED)


def clear_generated(db, matching: bool = False) -> dict[str, int]:  # noqa: ANN001
    """Answers and cover letters written from the old facts; with `matching`, cached match reviews too."""
    purposes = ["response", "cover_letter"] + (["matching"] if matching else [])
    with db._tx() as conn:
        answers = conn.execute(delete(answer_cache)).rowcount
        cached = conn.execute(delete(llm_cache).where(llm_cache.c.purpose.in_(purposes))).rowcount
    return {"generated_answers_cleared": answers, "llm_cache_cleared": cached}


def request_rescore(db) -> None:  # noqa: ANN001
    db.set_state(RESCORE_KEY, f"{time.time():.3f}")


def rescore_pending(db) -> bool:  # noqa: ANN001
    return bool(db.get_state(RESCORE_KEY))


def rescore_due(db, quiet: float = QUIET_SECONDS) -> bool:  # noqa: ANN001
    v = db.get_state(RESCORE_KEY)
    try:
        return bool(v) and time.time() - float(v) >= quiet
    except ValueError:
        return True


def rescore(db, matching) -> dict[str, int]:  # noqa: ANN001
    """Re-score every posting a profile change can affect, in place. Called by the agent."""
    db.set_state(RESCORE_KEY, "")
    clear_generated(db, matching=True)
    jobs = db.list_jobs(status=[s.value for s in RESCORE_STATUSES], limit=20000)
    out = matching.score_pending(jobs=jobs) if jobs else {}
    db.log(f"Profile changed: re-scored {len(jobs)} postings", "matching", data=out)
    return out


def resolve_open_questions(db, profile) -> dict[str, int]:  # noqa: ANN001
    """Answer every open application question the profile now answers on its own (a field it covers, a saved
    answer), so a fact the user just added is never asked again. Only deterministic answers count: nothing here
    calls a model or writes free text. A paused application whose last question this answers goes back into the
    queue, the same as answering it on the Needs Attention page."""
    from .agents.profile import choose_option

    answered, resumed = 0, 0
    touched: set[str] = set()
    for q in db.list_questions("open"):
        job = db.get_job(q.job_id)
        if job is None or job.status != JobStatus.NEEDS_INPUT or q.reason in ("attestation", "upload"):
            continue  # an attestation is always the user's to make
        try:
            ans = profile.answer(q.question, q.field_type or "text", job.company or "")
        except Exception:  # noqa: BLE001 - one odd label never stops the rest
            continue
        if ans is None or not isinstance(ans.value, str) or not ans.value.strip():
            continue
        text = choose_option(q.options, ans) if q.options else ans.value
        if not text:
            continue
        db.answer_questions([q.id], text)
        answered += 1
        touched.add(q.job_id)
    for jid in touched:
        if db.open_question_count(jid) == 0:
            db.set_job_status(jid, JobStatus.QUEUED_AUTO, actor="system", reason="profile now answers its questions")
            resumed += 1
    if answered:
        db.log(f"Your profile answered {answered} waiting question(s); {resumed} application(s) resumed", "profile")
    return {"questions_answered": answered, "applications_resumed": resumed}

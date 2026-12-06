"""Application lifecycle state machine.

The pipeline has always tracked a job with `JobStatus` (what the code and the dashboard act on). The lifecycle
below is the spec's finer-grained view of the same thing. It is derived from the status, plus checkpoints the
application flow records while it works through a form:

    DISCOVERED -> NORMALIZED -> (FILTERED | SCORED -> QUEUED | REVIEW_REQUIRED | SKIPPED)
    QUEUED -> IN_PROGRESS -> FORM_ANALYSIS <-> FORM_COMPLETION -> READY_TO_SUBMIT -> SUBMITTED -> VERIFIED
    IN_PROGRESS -> AUTHENTICATION_REQUIRED | HUMAN_VERIFICATION_REQUIRED | REVIEW_REQUIRED (open questions)
    IN_PROGRESS -> RETRY_SCHEDULED (transient failure, bounded backoff) -> QUEUED
    IN_PROGRESS -> FAILED (permanent failure or retries exhausted: the dead-letter state)

Every status change goes through `check()` in the database layer, inside the same transaction that writes it,
and is persisted to `state_transitions`. The rules that matter most for safety:

  * only the application flow can put a job in SUBMITTED / SUBMIT_UNCERTAIN / DRY_RUN_OK, and only from APPLYING;
  * the system can never move a job out of SUBMITTED or SUBMIT_UNCERTAIN; only the user can (they say whether an
    uncertain submit went through), so a job whose submission is in doubt is never resubmitted automatically.
    The one exception narrows doubt rather than adding risk: the employer's own "we received your application"
    email (actor "email") may confirm an uncertain submit, or one paused on its verification step, as SUBMITTED.
"""
from __future__ import annotations

from datetime import timedelta
from enum import Enum

from ..models import JobStatus as S


class Lifecycle(str, Enum):
    DISCOVERED = "DISCOVERED"
    NORMALIZED = "NORMALIZED"
    FILTERED = "FILTERED"
    SCORED = "SCORED"
    QUEUED = "QUEUED"
    IN_PROGRESS = "IN_PROGRESS"
    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    HUMAN_VERIFICATION_REQUIRED = "HUMAN_VERIFICATION_REQUIRED"
    FORM_ANALYSIS = "FORM_ANALYSIS"
    FORM_COMPLETION = "FORM_COMPLETION"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    READY_TO_SUBMIT = "READY_TO_SUBMIT"
    SUBMITTED = "SUBMITTED"
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    SKIPPED = "SKIPPED"


L = Lifecycle

STATUS_LIFECYCLE: dict[S, Lifecycle] = {
    S.NEW: L.NORMALIZED,               # ingest sanitizes and dedupes before the first save
    S.REJECTED: L.FILTERED,
    S.SKIPPED: L.SKIPPED,
    S.EXPIRED: L.SKIPPED,
    S.DUPLICATE: L.SKIPPED,
    S.QUEUED_REVIEW: L.REVIEW_REQUIRED,
    S.NEEDS_INPUT: L.REVIEW_REQUIRED,
    S.QUEUED_AUTO: L.QUEUED,
    S.APPLYING: L.IN_PROGRESS,
    S.NEEDS_LOGIN: L.AUTHENTICATION_REQUIRED,
    S.NEEDS_HUMAN: L.HUMAN_VERIFICATION_REQUIRED,
    S.DRY_RUN_OK: L.READY_TO_SUBMIT,   # a dry run stops at the Submit button
    S.SUBMIT_UNCERTAIN: L.SUBMITTED,   # Submit clicked, confirmation not seen
    S.SUBMITTED: L.VERIFIED,           # confirmation page or email seen
    S.RETRY_SCHEDULED: L.RETRY_SCHEDULED,
    S.FAILED: L.FAILED,
}

# Checkpoints are recorded while a job is APPLYING; they refine IN_PROGRESS without changing the status.
CHECKPOINTS = (L.IN_PROGRESS, L.FORM_ANALYSIS, L.FORM_COMPLETION, L.READY_TO_SUBMIT)

# Statuses only the application flow produces, and only from APPLYING.
OUTCOMES = {S.SUBMITTED, S.SUBMIT_UNCERTAIN, S.DRY_RUN_OK, S.NEEDS_INPUT, S.NEEDS_HUMAN, S.NEEDS_LOGIN,
            S.RETRY_SCHEDULED, S.FAILED}
# The system never moves a job out of these.
PROTECTED = {S.SUBMITTED, S.SUBMIT_UNCERTAIN}
# What the user may do with a protected job (dashboard: "it was submitted" / "not submitted, retry" / skip).
USER_EXITS = {
    S.SUBMIT_UNCERTAIN: {S.SUBMITTED, S.QUEUED_AUTO, S.SKIPPED},
    S.SUBMITTED: {S.SKIPPED},
}


# An employer's confirmation email may settle these as SUBMITTED (nothing else, and only when it matched exactly).
EMAIL_CONFIRMS = {S.SUBMIT_UNCERTAIN, S.NEEDS_HUMAN}


class InvalidTransition(ValueError):
    def __init__(self, old: S | None, new: S, actor: str):
        super().__init__(f"illegal transition {old.value if old else None} -> {new.value} by {actor}")
        self.old, self.new, self.actor = old, new, actor


def allowed(old: S | None, new: S, actor: str = "system") -> bool:
    if old == new:
        return True
    if old is None:
        # First save. Discovery inserts NEW / DUPLICATE; imports and fixtures may insert a job in any state.
        # It is recorded as DISCOVERED -> <state>, and every later change is validated.
        return True
    if actor == "email":
        return new == S.SUBMITTED and old in EMAIL_CONFIRMS
    if old in PROTECTED:
        return actor == "user" and new in USER_EXITS[old]
    if actor == "user":
        return True  # the person can approve, skip, retry or mark any other job
    if new in OUTCOMES:
        if new == S.FAILED and old == S.RETRY_SCHEDULED:
            return True  # a scheduled retry that turned permanent (e.g. the posting was removed)
        return old == S.APPLYING
    if new == S.APPLYING:
        return True  # claim from the queue, a human-assisted session, or a direct CLI apply
    if old == S.APPLYING:
        # Leaving APPLYING without an outcome: restart recovery requeues it (Submit was never clicked),
        # the pre-flight duplicate check, or the posting disappeared.
        return new in {S.QUEUED_AUTO, S.DUPLICATE, S.EXPIRED}
    return True  # discovery, scoring and recheck move freely among the pre-application statuses


def check(old: S | None, new: S, actor: str = "system") -> None:
    if not allowed(old, new, actor):
        raise InvalidTransition(old, new, actor)


def path(old: S | None, new: S) -> list[tuple[Lifecycle | None, Lifecycle]]:
    """The lifecycle edges to persist for a status change (scoring passes through SCORED)."""
    to = STATUS_LIFECYCLE[new]
    if old is None:
        return [(L.DISCOVERED, to)]
    frm = STATUS_LIFECYCLE[old]
    if old == S.NEW and new in {S.QUEUED_AUTO, S.QUEUED_REVIEW, S.SKIPPED}:
        return [(frm, L.SCORED), (L.SCORED, to)]
    return [(frm, to)]


def retry_delay(n: int, base_minutes: float, max_minutes: float) -> timedelta:
    """Exponential backoff for the n-th retry (1-based): base, 2*base, 4*base ... capped."""
    return timedelta(minutes=min(max_minutes, base_minutes * 2 ** max(0, n - 1)))

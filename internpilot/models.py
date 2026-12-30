"""Core domain models."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobStatus(str, Enum):
    NEW = "new"                    # discovered, not yet scored
    QUEUED_AUTO = "queued_auto"    # score >= auto threshold, waiting to apply
    QUEUED_REVIEW = "queued_review"  # needs a human yes/no
    SKIPPED = "skipped"            # below review threshold
    REJECTED = "rejected"          # fails a mandatory eligibility requirement
    APPLYING = "applying"
    SUBMITTED = "submitted"
    DRY_RUN_OK = "dry_run_ok"      # form filled successfully, not submitted
    NEEDS_INPUT = "needs_input"    # unanswered question; see pending_questions
    NEEDS_HUMAN = "needs_human"    # CAPTCHA / verification challenge
    NEEDS_LOGIN = "needs_login"    # portal requires an account/session
    FAILED = "failed"
    EXPIRED = "expired"
    DUPLICATE = "duplicate"
    SUBMIT_UNCERTAIN = "submit_uncertain"  # Submit was clicked but the outcome is unknown: never auto-retried
    RETRY_SCHEDULED = "retry_scheduled"    # transient failure; requeued at next_attempt_at (bounded backoff)


ACTIVE_TERMINAL = {JobStatus.SUBMITTED, JobStatus.DUPLICATE}


_ws = re.compile(r"\s+")
_noise = re.compile(r"[\(\[].*?[\)\]]|\b(19|20)\d\d\b|\b(summer|fall|spring|winter)\b|[^a-z0-9 ]")
_corp = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|technologies|technology|the)\b")


def norm(text: str | None) -> str:
    return _ws.sub(" ", (text or "").lower()).strip()


def norm_company(name: str | None) -> str:
    n = re.sub(r"[^a-z0-9 ]", " ", norm(name))
    return _ws.sub(" ", _corp.sub(" ", n)).strip()


# Job-board names that describe the board rather than name the employer ("Raft Company Website",
# "Astera Labs Early Career - North America 2027", "Jobs at UHS", "Aptima Inc. (All Jobs)").
_BOARD_NOISE = re.compile(
    r"\s*(?:[-–|:,]\s*)?(?:\(all jobs\)|company website|careers? page|careers? site|careers?|jobs? board|jobs?|"
    r"university (?:jobs|recruiting|programs?)|early[- ]careers?(?:\s*[-–].*)?|internship programs?|"
    r"student programs?(?: job board)?|campus(?: recruiting)?)\s*$", re.I)


def clean_company(name: str | None) -> str:
    """The employer's name without job-board wording around it. A name that would be left empty is kept."""
    raw = re.sub(r"\s+", " ", (name or "")).strip()
    n = re.sub(r"^(?:jobs|careers) at\s+", "", raw, flags=re.I)
    for _ in range(3):
        m = _BOARD_NOISE.sub("", n).strip(" -–|:,")
        if m == n:
            break
        n = m
    return n if len(n) >= 2 else raw


def norm_title(title: str | None) -> str:
    return _ws.sub(" ", _noise.sub(" ", norm(title))).strip()


def city_of(location: str | None) -> str:
    return norm((location or "").split(",")[0])


_TERM = re.compile(r"\b(summer|fall|autumn|spring|winter)\s*[-'’]?\s*(20\d\d)\b", re.I)


def make_dedupe_key(company: str, title: str, location: str | None) -> str:
    """Same employer, same normalized title, same city. The term stays in the key: "Spring 2027 Software
    Engineering Internship" and "Summer 2027 Software Engineering Internship" are different positions."""
    key = f"{norm_company(company)}|{norm_title(title)}|{city_of(location)}"
    m = _TERM.search(title or "")
    if m:
        term = "fall" if m.group(1).lower() == "autumn" else m.group(1).lower()
        key += f"|{term}{m.group(2)}"
    return key


class Job(BaseModel):
    id: str = ""
    source: str
    external_id: str = ""
    company: str
    title: str
    location: str = ""
    remote: bool = False
    description: str = ""
    url: str = ""
    apply_url: str = ""
    posted_at: datetime | None = None
    deadline: datetime | None = None
    discovered_at: datetime = Field(default_factory=utcnow)
    last_seen_at: datetime = Field(default_factory=utcnow)
    ats: str = "unknown"
    status: JobStatus = JobStatus.NEW
    score: float | None = None
    score_breakdown: dict = Field(default_factory=dict)
    explanation: str = ""
    flags: list[str] = Field(default_factory=list)
    dedupe_key: str = ""
    duplicate_of: str | None = None
    lifecycle: str = ""                    # spec lifecycle state, maintained by the database layer
    retry_count: int = 0                   # transient failures retried so far
    next_attempt_at: datetime | None = None
    # Discovery facts (0010). posted_at is the employer's own date; discovered_at is when InternPilot first saw the
    # posting; updated_at is when its content last changed; last_seen_at is when a source last confirmed it is open.
    updated_at: datetime | None = None
    content_hash: str = ""
    closed_at: datetime | None = None
    missing_count: int = 0
    season: str = ""                       # as the posting states it (e.g. "Summer 2027"), else ""
    compensation: str = ""                 # as the source states it, else "" (never estimated)
    workplace: str = ""                    # remote | hybrid | onsite when the source says, else ""
    # 0012: classify.py's verdict (internship | uncertain | new_grad | apprenticeship | full_time) and confidence;
    # where the listing came from (official | community | import); the structured match result.
    kind: str = "internship"
    kind_confidence: float | None = None
    source_confidence: str = ""
    match: dict = Field(default_factory=dict)

    def model_post_init(self, __context) -> None:  # noqa: D401
        if not self.dedupe_key:
            self.dedupe_key = make_dedupe_key(self.company, self.title, self.location)
        if not self.id:
            basis = f"{self.source}|{self.external_id or self.apply_url or self.dedupe_key}"
            self.id = hashlib.sha1(basis.encode()).hexdigest()[:16]


class AppStatus(str, Enum):
    RUNNING = "running"
    SUBMITTED = "submitted"
    DRY_RUN_OK = "dry_run_ok"
    NEEDS_INPUT = "needs_input"
    NEEDS_HUMAN = "needs_human"
    NEEDS_LOGIN = "needs_login"
    FAILED = "failed"
    EXPIRED = "expired"
    UNCERTAIN = "uncertain"
    CANCELLED = "cancelled"        # the person cancelled it before Submit; nothing was sent


class Application(BaseModel):
    id: int | None = None
    job_id: str
    status: AppStatus = AppStatus.RUNNING
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    attempt: int = 1
    ats: str = "unknown"
    confirmation: str | None = None
    receipt_path: str | None = None
    screenshots: list[str] = Field(default_factory=list)
    answers: dict = Field(default_factory=dict)   # label -> value actually entered
    answer_sources: dict = Field(default_factory=dict)  # label -> profile | kb | rule | llm
    error: str | None = None
    dry_run: bool = True
    checkpoint: str | None = None   # last lifecycle checkpoint reached (FORM_ANALYSIS ... READY_TO_SUBMIT)
    # Auto Submit: {"authorization": {batch_id, source, authorized_at}, "posting": {...}, "checks": {...},
    #               "verification": {kinds, confirmation, message, url, receipt}}
    evidence: dict = Field(default_factory=dict)
    resume_path: str | None = Field(default=None, exclude=True)  # the file this attempt attaches (not stored)
    checks: list = Field(default_factory=list, exclude=True)     # answers to confirm before a live Submit (not stored)


class PendingQuestion(BaseModel):
    id: int | None = None
    job_id: str
    application_id: int | None = None
    question: str
    field_type: str = "text"
    options: list[str] = Field(default_factory=list)
    reason: str = "unknown"   # unknown | sensitive | attestation | upload | check (confirm the answer held in `answer`)
    answer: str | None = None
    status: str = "open"      # open | answered | dismissed
    created_at: datetime = Field(default_factory=utcnow)

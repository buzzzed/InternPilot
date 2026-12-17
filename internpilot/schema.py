"""SQLAlchemy Core schema: the single source of truth for the database layout.

Column types mirror the SQLite tables the project has used since the start (timestamps as ISO-8601 text,
JSON as text), so existing databases are adopted in place by the Alembic baseline without copying data.
The same definitions create the schema on PostgreSQL. Changes to this file need an Alembic migration in
internpilot/migrations/versions.
"""
from __future__ import annotations

from sqlalchemy import Column, Float, Index, Integer, LargeBinary, MetaData, Table, Text, text

metadata = MetaData()

_AUTO = {"sqlite_autoincrement": True}  # never reuse ids (submit intents are keyed by application id)

jobs = Table(
    "jobs", metadata,
    Column("id", Text, primary_key=True),
    Column("source", Text), Column("external_id", Text), Column("company", Text), Column("title", Text),
    Column("location", Text), Column("remote", Integer), Column("description", Text), Column("url", Text),
    Column("apply_url", Text), Column("posted_at", Text), Column("deadline", Text), Column("discovered_at", Text),
    Column("last_seen_at", Text), Column("ats", Text), Column("status", Text), Column("score", Float),
    Column("score_breakdown", Text), Column("explanation", Text), Column("flags", Text), Column("dedupe_key", Text),
    Column("duplicate_of", Text),
    # 0002_lifecycle
    Column("lifecycle", Text), Column("retry_count", Integer, server_default=text("0")),
    Column("next_attempt_at", Text),
    # 0010_discovery_engine: when the posting's content last changed (not when it was last fetched), when it was
    # seen closed, how many successful fetches in a row missed it, and facts the source states (never guessed).
    Column("updated_at", Text), Column("content_hash", Text), Column("closed_at", Text),
    Column("missing_count", Integer, server_default=text("0")), Column("season", Text), Column("compensation", Text),
    Column("workplace", Text),
    # 0012_discovery_quality: what the posting is (classify.py) and how sure; where it came from (official employer
    # source, community list, import); the structured match result (eligibility, fit components, explanation).
    Column("kind", Text), Column("kind_confidence", Float), Column("source_confidence", Text), Column("match", Text),
)
Index("ix_jobs_status", jobs.c.status)
Index("ix_jobs_company", jobs.c.company)                 # 0012
Index("ix_jobs_posted", jobs.c.posted_at)                # 0010
Index("ix_jobs_source", jobs.c.source)                   # 0010

# 0010_discovery_engine: the employer directory. One row per employer job board (ATS + board id); discovery asks
# each board on its own schedule and records its health, so a failing source shows in Settings, not as stale data.
employers = Table(
    "employers", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", Text, nullable=False), Column("ats", Text, nullable=False), Column("token", Text, nullable=False),
    Column("careers_url", Text), Column("origin", Text),        # config | community | user | directory
    Column("enabled", Integer, server_default=text("1")),
    Column("created_at", Text), Column("last_attempt_at", Text), Column("last_success_at", Text),
    Column("next_sync_at", Text), Column("failures", Integer, server_default=text("0")), Column("last_error", Text),
    Column("postings", Integer), Column("internships", Integer),
    # 0012_discovery_quality: directory facts (sources/employers.yaml), conditional-request validator, and health:
    # successful reads in a row that found no internships, when it last had some, the last read's duration, and a
    # flag when it looks broken (stopped listing, repeated failures).
    Column("tier", Text), Column("domain", Text), Column("industry", Text), Column("aliases", Text),
    Column("university_url", Text), Column("limitations", Text), Column("etag", Text),
    Column("last_nonempty_at", Text), Column("flag", Text), Column("employer_key", Text),
    Column("empty_streak", Integer, server_default=text("0")), Column("last_ms", Integer),
    **_AUTO,
)

# 0012: one row per employer read (kept 14 days) for success rate, latency and regression checks.
employer_syncs = Table(
    "employer_syncs", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("employer_id", Integer), Column("at", Text), Column("ok", Integer), Column("ms", Integer),
    Column("internships", Integer), Column("new", Integer), Column("not_modified", Integer), Column("error", Text),
    **_AUTO,
)
Index("ix_employer_syncs_at", employer_syncs.c.at)
Index("ux_employers_board", employers.c.ats, employers.c.token, unique=True)
Index("ix_employers_next", employers.c.next_sync_at)
Index("ix_jobs_dedupe", jobs.c.dedupe_key)
Index("ix_jobs_apply", jobs.c.apply_url)
Index("ix_jobs_lifecycle", jobs.c.lifecycle)          # 0003_dashboard_indexes
Index("ix_jobs_discovered", jobs.c.discovered_at)
Index("ix_jobs_score", jobs.c.score)

applications = Table(
    "applications", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("job_id", Text), Column("status", Text), Column("started_at", Text), Column("finished_at", Text),
    Column("attempt", Integer), Column("ats", Text), Column("confirmation", Text), Column("receipt_path", Text),
    Column("screenshots", Text), Column("answers", Text), Column("error", Text), Column("dry_run", Integer),
    Column("checkpoint", Text),  # 0002_lifecycle
    Column("answer_sources", Text),  # 0004_answer_sources
    # 0006_auto_submit: the batch that authorized a live submit, the pre-submit checks, and the confirmation
    # evidence (page URL, message, reference number, receipt) behind a Submitted / Submission Uncertain verdict.
    Column("evidence", Text),
    **_AUTO,
)
Index("ix_apps_job", applications.c.job_id)
Index("ix_apps_started", applications.c.started_at)
Index("ix_apps_status", applications.c.status)

pending_questions = Table(
    "pending_questions", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("job_id", Text), Column("application_id", Integer), Column("question", Text), Column("field_type", Text),
    Column("options", Text), Column("reason", Text), Column("answer", Text), Column("status", Text),
    Column("created_at", Text),
    **_AUTO,
)
Index("ix_questions_status", pending_questions.c.status, pending_questions.c.job_id)

kb_answers = Table(
    "kb_answers", metadata,
    Column("qkey", Text, primary_key=True),
    Column("question", Text), Column("answer", Text), Column("source", Text), Column("updated_at", Text),
    # 0005_candidate_memory: what kind of question this answers, where it may be reused, and when it was verified.
    # scope is "general" (any employer) or "company:<normalized name>" (only that employer).
    Column("category", Text), Column("scope", Text, server_default=text("'general'")),
    Column("reusable", Integer, server_default=text("1")), Column("context", Text), Column("verified_at", Text),
    # 0011_candidate_profile: sensitive answers never reach a model; disabled ones are kept but unused.
    Column("sensitive", Integer, server_default=text("0")), Column("enabled", Integer, server_default=text("1")),
    Column("expires_at", Text),
)

# 0005_candidate_memory: how every form field was resolved (verified memory, profile rule, retrieval, LLM
# reasoning, left blank, or sent to the person). Powers the internal autonomy metrics.
question_log = Table(
    "question_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", Text), Column("job_id", Text), Column("application_id", Integer), Column("company", Text),
    Column("question", Text), Column("qkey", Text), Column("field_type", Text), Column("required", Integer),
    Column("category", Text), Column("stage", Text), Column("outcome", Text), Column("detail", Text),
    **_AUTO,
)
Index("ix_question_log_stage", question_log.c.stage, question_log.c.qkey)

events = Table(
    "events", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", Text), Column("level", Text), Column("agent", Text), Column("job_id", Text), Column("message", Text),
    Column("data", Text),
    **_AUTO,
)
Index("ix_events_level", events.c.level, events.c.id)

llm_usage = Table(
    "llm_usage", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", Text), Column("purpose", Text), Column("model", Text), Column("input_tokens", Integer),
    Column("output_tokens", Integer), Column("cost_usd", Float),
    Column("job_id", Text), Column("session_id", Text), Column("cached", Integer, server_default=text("0")),
    # 0013_cost_platform: one accounting row per call, cache hit, failure or uncertain outcome
    Column("provider", Text), Column("tier", Integer), Column("cache_read_tokens", Integer),
    Column("cache_write_tokens", Integer), Column("reasoning_tokens", Integer), Column("latency_ms", Integer),
    Column("status", Text), Column("attempt", Integer), Column("escalated", Integer), Column("validated", Integer),
    Column("estimate_usd", Float), Column("baseline_usd", Float),
    **_AUTO,
)
Index("ix_usage_job", llm_usage.c.job_id)
Index("ix_usage_ts", llm_usage.c.ts)

# 0013_cost_platform: how often each tier settled a routine operation (tier 0 = deterministic, no model)
op_counts = Table(
    "op_counts", metadata,
    Column("day", Text, primary_key=True), Column("purpose", Text, primary_key=True),
    Column("tier", Integer, primary_key=True), Column("n", Integer, server_default=text("0")),
)
# 0013_cost_platform: validated fill plans for unfamiliar application forms, keyed by the form's structure (labels,
# types and options only: no answers, no personal data)
form_plans = Table(
    "form_plans", metadata,
    Column("key", Text, primary_key=True), Column("host", Text), Column("plan", Text), Column("model", Text),
    Column("created_at", Text), Column("hits", Integer, server_default=text("0")),
)
# 0013_cost_platform: public company research (employer briefs), reused until it expires
research_cache = Table(
    "research_cache", metadata,
    Column("key", Text, primary_key=True), Column("company", Text), Column("kind", Text), Column("body", Text),
    Column("created_at", Text), Column("expires_at", Text),
)

state = Table(
    "state", metadata,
    Column("key", Text, primary_key=True),
    Column("value", Text),
)

embeddings = Table(
    "embeddings", metadata,
    Column("key", Text, primary_key=True),
    Column("model", Text), Column("dim", Integer), Column("vec", LargeBinary), Column("created_at", Text),
)

answer_cache = Table(
    "answer_cache", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("scope", Text), Column("question", Text), Column("answer", Text), Column("model", Text),
    Column("created_at", Text), Column("uses", Integer, server_default=text("0")),
    **_AUTO,
)
Index("ix_answer_scope", answer_cache.c.scope)

llm_cache = Table(
    "llm_cache", metadata,
    Column("key", Text, primary_key=True),
    Column("purpose", Text), Column("model", Text), Column("output", Text), Column("created_at", Text),
    Column("hits", Integer, server_default=text("0")),
)

# 0006_auto_submit: jobs an Apply click authorized for live submission while Auto Submit was on. Only these are ever
# submitted; turning Auto Submit off revokes every authorization that has not been used.
submit_authorizations = Table(
    "submit_authorizations", metadata,
    Column("job_id", Text, primary_key=True),
    Column("batch_id", Text, nullable=False), Column("source", Text), Column("authorized_at", Text),
    Column("revoked_at", Text), Column("revoked_reason", Text),
)

# Write-ahead record of every live Submit click. A 'pending' row that outlives its process means the outcome is
# unknown: the job becomes submit_uncertain and is never resubmitted automatically.
submit_intents = Table(
    "submit_intents", metadata,
    Column("application_id", Integer, primary_key=True, autoincrement=False),
    Column("job_id", Text, nullable=False), Column("dedupe_key", Text), Column("apply_url", Text),
    Column("state", Text, nullable=False), Column("created_at", Text), Column("resolved_at", Text),
)
_OPEN = text("state IN ('pending','uncertain')")
Index("ux_intent_open", submit_intents.c.job_id, unique=True, sqlite_where=_OPEN, postgresql_where=_OPEN)
Index("ix_intent_key", submit_intents.c.dedupe_key)

# 0002_lifecycle: every status change and checkpoint, in order.
state_transitions = Table(
    "state_transitions", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", Text, nullable=False),
    Column("job_id", Text, nullable=False),
    Column("application_id", Integer),
    Column("kind", Text, nullable=False),          # status | checkpoint
    Column("from_status", Text), Column("to_status", Text),
    Column("from_state", Text), Column("to_state", Text, nullable=False),
    Column("actor", Text), Column("reason", Text),
    **_AUTO,
)
Index("ix_transitions_job", state_transitions.c.job_id, state_transitions.c.id)

# 0007_outreach: recruiter outreach. Presets are guidance for the writer; each recruiter found at a company you picked
# gets at most one message (unique contact_id), which you send yourself from your own browser or mail client.
outreach_presets = Table(
    "outreach_presets", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", Text, nullable=False), Column("guidance", Text, nullable=False), Column("channel", Text, nullable=False),
    Column("is_default", Integer, server_default=text("0")), Column("created_at", Text), Column("updated_at", Text),
    **_AUTO,
)

outreach_contacts = Table(
    "outreach_contacts", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("contact_key", Text, nullable=False, unique=True),
    Column("company", Text, nullable=False), Column("company_key", Text, nullable=False),
    Column("name", Text, nullable=False), Column("title", Text), Column("linkedin_url", Text), Column("email", Text),
    Column("source", Text, nullable=False), Column("source_url", Text),
    Column("relevance", Integer, server_default=text("0")), Column("reason", Text),
    Column("found_at", Text), Column("dismissed", Integer, server_default=text("0")),
    # 0009_recruiter_research: what web research verified (evidence and checks are JSON lists)
    Column("confidence", Text), Column("headline", Text), Column("location", Text), Column("focus", Text),
    Column("evidence", Text), Column("checks", Text), Column("doubts", Text), Column("verified_at", Text),
    **_AUTO,
)
Index("ix_outreach_contacts_company", outreach_contacts.c.company_key)
Index("ix_outreach_contacts_linkedin", outreach_contacts.c.linkedin_url)

outreach_messages = Table(
    "outreach_messages", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("contact_id", Integer, nullable=False, unique=True),
    Column("company", Text, nullable=False), Column("job_id", Text), Column("preset_id", Integer),
    Column("channel", Text, nullable=False), Column("subject", Text), Column("body", Text, nullable=False),
    Column("status", Text, nullable=False), Column("edited", Integer, server_default=text("0")),
    Column("created_at", Text), Column("updated_at", Text), Column("opened_at", Text), Column("sent_at", Text),
    **_AUTO,
)
Index("ix_outreach_messages_status", outreach_messages.c.status, outreach_messages.c.sent_at)

# 0009_recruiter_research: one row per company researched (time, searches, tokens, cost, what was kept or dropped).
outreach_research = Table(
    "outreach_research", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("company", Text, nullable=False), Column("company_key", Text, nullable=False),
    Column("started_at", Text, nullable=False), Column("seconds", Float),
    Column("searches", Integer), Column("input_tokens", Integer), Column("output_tokens", Integer),
    Column("cost_usd", Float), Column("model", Text), Column("candidates", Integer), Column("kept", Integer),
    Column("dropped", Text), Column("queries", Text), Column("notes", Text), Column("status", Text, nullable=False),
    **_AUTO,
)
Index("ix_outreach_research_company", outreach_research.c.company_key, outreach_research.c.started_at)

# 0008_mail: employer emails read (read-only) from the user's Outlook mailbox. Only messages that plausibly concern an
# application are kept, with a short snippet rather than the whole body; codes are shown to the user, never typed.
emails = Table(
    "emails", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("message_id", Text, nullable=False, unique=True),
    Column("received_at", Text, nullable=False),
    Column("sender_name", Text), Column("sender_address", Text), Column("subject", Text), Column("snippet", Text),
    Column("kind", Text, nullable=False),            # confirmation | rejection | interview | assessment | security_code | other
    Column("code", Text),
    Column("classified_by", Text, nullable=False),   # rules | llm
    Column("company", Text), Column("job_id", Text), Column("application_id", Integer),
    Column("match", Text, nullable=False),           # exact | company | ambiguous | none
    Column("action", Text), Column("web_link", Text), Column("created_at", Text),
    Column("dismissed", Integer, server_default=text("0")),
    **_AUTO,
)
Index("ix_emails_job", emails.c.job_id, emails.c.received_at)
Index("ix_emails_kind", emails.c.kind, emails.c.received_at)

# 0011_candidate_profile: every resume uploaded, which one applications attach, and what was read from it.
resumes = Table(
    "resumes", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("sha256", Text, nullable=False), Column("filename", Text), Column("stored", Text),
    Column("bytes", Integer), Column("uploaded_at", Text), Column("active", Integer, server_default=text("0")),
    Column("extracted", Text), Column("extracted_at", Text), Column("extract_model", Text), Column("extract_error", Text),
    **_AUTO,
)
Index("ix_resumes_sha", resumes.c.sha256)

# Tailored résumés (decision 078): one row per version made for a job; the approved one is what applications to that
# job attach. `keywords` holds matched / related / missing skills; `text` the plain text, for comparing versions.
tailored_resumes = Table(
    "tailored_resumes", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("job_id", Text, nullable=False), Column("sha256", Text, nullable=False),
    Column("created_at", Text), Column("coverage", Integer), Column("approved", Integer, server_default=text("0")),
    Column("keywords", Text), Column("text", Text), Column("filename", Text),
    **_AUTO,
)
Index("ix_tailored_job", tailored_resumes.c.job_id)

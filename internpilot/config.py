"""Typed configuration loaded from YAML, with environment-variable overrides.

Every threshold and limit the agent uses lives here so behaviour is auditable and
changeable without touching code.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator


class RunwayConfig(BaseModel):
    """Runway (app.joinrunway.io) has no public API. This source reads the explore
    page from *your own* logged-in browser session. Off by default: review
    Runway's Terms before enabling it."""

    enabled: bool = False
    start_url: str = "https://app.joinrunway.io/explore"
    max_rows: int = 300
    min_match_pct: int = 85


class DiscoveryConfig(BaseModel):
    interval_minutes: int = 60
    greenhouse_boards: list[str] = Field(default_factory=list)
    lever_companies: list[str] = Field(default_factory=list)
    ashby_orgs: list[str] = Field(default_factory=list)
    smartrecruiters_companies: list[str] = Field(default_factory=list)
    import_files: list[str] = Field(default_factory=list)
    # Independent discovery (employer directory). Boards with open internships are read every interval_minutes,
    # quiet ones up to 6x less often; a pass reads at most max_boards_per_run due boards, concurrency at a time.
    directory: bool = True
    community: bool = True                 # grow the directory from the MIT-licensed community internship list
    community_interval_minutes: int = 180
    concurrency: int = 8
    max_boards_per_run: int = 600
    # How often the agent wakes to read the boards that are due (each board keeps its own schedule: priority
    # employers every 20 minutes, see agents/discovery.py), and how often an account copies the shared catalog.
    tick_minutes: int = 5
    catalog_copy_minutes: int = 10
    discover_while_paused: bool = True     # pausing stops applying, not finding internships
    fixture_url: str | None = None  # simulated portal job feed (demo/tests)
    runway: RunwayConfig = Field(default_factory=RunwayConfig)
    # Multi-user beta: read listings from the shared catalog's database (found once by the catalog process for
    # everyone) instead of reading employer boards here. Set by the gateway through INTERNPILOT_CATALOG_DB.
    catalog_db: str | None = None
    title_must_match: str = r"\b(intern|interns|internship|co-?op)\b"
    max_age_days: int = 60
    request_timeout_s: float = 20.0


class TargetsConfig(BaseModel):
    terms: list[str] = Field(default_factory=lambda: ["summer"])
    target_year: int = 2027
    countries_allowed: list[str] = Field(default_factory=lambda: ["US"])
    preferred_locations: list[str] = Field(default_factory=list)
    preferred_companies: list[str] = Field(default_factory=list)
    excluded_companies: list[str] = Field(default_factory=list)
    # Interest areas or fields (knowledge/engineering.yaml: swe, embedded, structural, process, mechanical...), or
    # any phrase of your own. Empty: matching uses the fields of your major (My Profile), never someone else's.
    interests: list[str] = Field(default_factory=list)


class MatchingConfig(BaseModel):
    priority_threshold: int = 85      # applied first
    auto_apply_threshold: int = 75    # applied automatically, only when auto_queue is on
    # Off: the agent discovers and scores, and applies only to what you queue (Apply / Apply selected / Apply all).
    # On: postings at or above auto_apply_threshold are queued as soon as they are scored.
    auto_queue: bool = False
    review_threshold: int = 60        # review queue; below this: skipped
    use_llm: bool = True
    # Stage 2 semantic matching: "auto" uses the local sentence-transformer when fastembed is installed.
    embedder: Literal["auto", "semantic", "hashing"] = "auto"
    # LLM eligibility review (Stage 3) runs only on postings that passed the rules and scored in [low, high].
    # On the inexpensive model it costs ~$0.0004 per posting, so the band covers everything that could apply.
    llm_band_low: int = 55
    llm_band_high: int = 100
    max_llm_adjust: int = 10
    # Discovery can bring thousands of postings at once. A pass scores them all with the rules first (no model, no
    # cost); only postings that pass and come within `quick_margin` of the review line get the semantic stage, and at
    # most `llm_reviews_per_pass` of those (best first) get the AI review.
    quick_margin: int = 20
    llm_reviews_per_pass: int = 40


class ConfidenceConfig(BaseModel):
    """How sure InternPilot must be about an answer (decision 082; internpilot/agents/confidence.py). Scores rank
    answers, they are not probabilities. Confidence only adds caution: no value here bypasses a check or a gate."""
    # off: not computed. shadow: recorded, nothing changes. auto: a low answer is never entered; another source is
    # tried (profile, model, standard answer) and what was less certain is listed on the application (decision 083).
    # enforce: low answers are asked (required) or left blank (optional), and an automatic Submit waits until the
    # person confirms every answer below high.
    mode: Literal["off", "shadow", "auto", "enforce"] = "auto"
    high: float = Field(default=0.80, ge=0, le=1)      # at or above: fill it
    medium: float = Field(default=0.50, ge=0, le=1)    # at or above: fill it and mark it "Check this"; below: low
    # A saved answer to a similar question is strong evidence from this similarity up. Two scales: the embedding
    # model's and word hashing's (matching.embedder) are not comparable.
    loose_semantic: float = Field(default=0.96, ge=0, le=1)
    loose_lexical: float = Field(default=0.92, ge=0, le=1)
    loose_gap: float = Field(default=0.08, ge=0, le=1)          # a different saved answer this close makes it low
    option_similarity: float = Field(default=0.70, ge=0, le=1)  # a form choice less like the answer than this makes it low

    @field_validator("mode", mode="before")
    @classmethod
    def _yaml_off(cls, v: Any) -> Any:
        return "off" if v is False else v   # YAML reads a bare `off` as false

    @model_validator(mode="after")
    def _ordered(self) -> ConfidenceConfig:
        if self.medium > self.high:
            raise ValueError("application.confidence.medium must not be above high")
        return self


class ApplicationConfig(BaseModel):
    auto_submit: bool = False      # master switch for real submissions
    dry_run: bool = True           # fill forms, screenshot, never click submit
    max_per_day: int = 25
    max_per_month: int = 10000            # completed applications per calendar month (a plan's allowance)
    max_total: int = 1_000_000            # completed applications ever (Economy's one-time trial)
    min_seconds_between: int = 60
    headless: bool = True
    # "Open browser" sessions draw a visible window (on a server: on the virtual display the website streams).
    # True runs them headless too; only the tests need it.
    assist_headless: bool = False
    resume_path: str = "data/resume.pdf"
    # Tailored résumés (decision 078): "approved" attaches a version the person approved for that job; "auto" makes
    # and attaches one per job from the verified profile; "off" always attaches resume_path.
    tailor: Literal["off", "approved", "auto"] = "approved"
    confidence: ConfidenceConfig = Field(default_factory=ConfidenceConfig)
    # full: answer everything the profile settles, including "not on my profile means no" and the statements every
    # applicant accepts; only checks, sign-ins and a short list of legal and private questions reach the person
    # (agents/autonomy.py, decision 083). ask: put every question without a stated answer to the person.
    autonomy: Literal["full", "ask"] = "full"
    page_timeout_ms: int = 30_000
    max_form_steps: int = 12
    attestations: Literal["pause", "use_kb"] = "use_kb"
    human_wait_minutes: int = 15
    workers: int = 3                  # concurrent browser contexts sharing one Chromium
    per_domain_concurrency: int = 2   # politeness: at most N live tabs on one portal host
    # Ashby refused 16 starts in 3 minutes ("submission is unavailable at this time"): space starts on one host.
    per_host_start_seconds: float = 20
    # Transient failures (timeouts, 5xx, browser crashes) are retried with exponential backoff; after
    # max_retries the job moves to FAILED, the dead-letter state, and waits for a person.
    max_retries: int = 3
    retry_base_minutes: float = 15
    retry_max_minutes: float = 360


class BudgetConfig(BaseModel):
    """Hard spending limits (internpilot/inference/budget.py). None turns a limit off; the daily limit is
    `LLMConfig.daily_budget_usd`. A managed account's policy can only lower these."""
    monthly_usd: float | None = 30.0
    per_application_usd: float | None = 0.03      # ceiling per application, all application purposes together
    per_application_calls: int | None = 24        # AI steps per application
    per_application_frontier: int | None = 1      # frontier-model escalations per application
    frontier_per_day: int | None = 20
    alert_fraction: float = 0.8                   # warn once a limit is this full


PROVIDER_PROFILES = ("anthropic", "openai", "gemini")


class LLMConfig(BaseModel):
    # anthropic/openai/gemini/...: each model's own provider from the registry; mock: every call to the offline mock
    # provider (development, benchmarks); none: no model at all (every task uses its deterministic path)
    provider: Literal["anthropic", "openai", "gemini", "openai_compatible", "ollama", "vllm", "mock", "none"] = \
        "anthropic"
    profile: str = "anthropic"            # tier -> model mapping from inference/models.yaml (anthropic|openai|gemini)
    tiers: dict[int, str] = Field(default_factory=dict)       # override single tiers, e.g. {2: "gpt-6.1-terra"}
    model: str = "claude-opus-5-5"        # tier 3 (frontier); kept for older configurations
    fast_model: str = "claude-haiku-5-5"  # tier 1 (cheap); kept for older configurations
    # purpose -> "fast" | "mid" | "capable" (starting tier) or a model id (pinned, no escalation). Empty: the task
    # policies in inference/router.py decide.
    routes: dict[str, str] = Field(default_factory=dict)
    models: dict[str, dict] = Field(default_factory=dict)     # add or override registry entries (e.g. a local model)
    # provider settings: {"openai": {"base_url": ..., "key_env": "OPENAI_API_KEY"}, "ollama": {"base_url": ...}}
    providers: dict[str, dict] = Field(default_factory=dict)
    failover_profile: str | None = None   # same-tier model from this profile when a provider is down
    # Legacy price overrides, USD per million tokens [input, output]; prices live in inference/models.yaml
    prices: dict[str, list[float]] = Field(default_factory=dict)
    cache: bool = True                    # exact-match cache of identical prompts
    prompt_cache: bool = True             # provider prompt caching of the stable prefix (instructions + facts)
    compress_context: bool = True         # send only requirement lines / question-relevant sentences
    scoring_effort: str = "low"
    writing_effort: str = "medium"
    daily_budget_usd: float = 3.0
    budgets: BudgetConfig = Field(default_factory=BudgetConfig)
    max_retries: int = 2                  # per call, transient provider errors only, exponential backoff
    retry_base_seconds: float = 1.0
    max_concurrent_calls: int = 4         # paid calls in flight at once in this process
    min_pass_rate: float = 0.5            # a tier failing validation more often than this is skipped for the task
    # BAML for structured answers (inference/baml_contracts.py, decision 087; needs `pip install baml-py==0.226.3`):
    # off; repair: a finished answer Pydantic can't parse is read by BAML before a dearer tier is paid;
    # prompt: also describe the answer's type in the prompt instead of sending a JSON schema. Per purpose if needed.
    baml: Literal["off", "repair", "prompt"] = "off"
    baml_purposes: dict[str, Literal["off", "repair", "prompt"]] = Field(default_factory=dict)
    mock_recordings: str | None = None    # JSONL of recorded responses for provider: mock
    web_search_per_k: float = 10.0        # USD per 1,000 Claude web searches (recruiter research), on top of tokens
    input_per_mtok: float = 4.0           # price assumed for a model the registry does not know (conservative)
    output_per_mtok: float = 20.0

    @field_validator("baml", "baml_purposes", mode="before")
    @classmethod
    def _yaml_off(cls, v: Any) -> Any:
        """YAML reads a bare `off` as False."""
        if isinstance(v, dict):
            return {k: "off" if x is False else x for k, x in v.items()}
        return "off" if v is False else v


GOOGLE_CLIENT_ID = re.compile(r"[0-9]{6,20}-[0-9a-z]{10,64}\.apps\.googleusercontent\.com")


class MailConfig(BaseModel):
    """Read-only Outlook (Microsoft Graph, delegated Mail.Read). Off until you connect from Settings.

    client_id is the Application (client) ID of an app registration you own (public client flows on); it is not a
    secret, but it stays in config.yaml or INTERNPILOT_OUTLOOK_CLIENT_ID, never in the repository. tenant
    (INTERNPILOT_OUTLOOK_TENANT) is "organizations" for school/work accounts, "consumers" for outlook.com, or your
    organization's domain or tenant ID, which a single-tenant registration requires."""

    provider: Literal["outlook", "gmail"] = "outlook"
    client_id: str = ""
    tenant: str = "organizations"
    # Gmail: an OAuth client of type "Desktop app" in a Google Cloud project you own. The client ID is not a secret;
    # the client secret is kept in the Keychain (or INTERNPILOT_GMAIL_CLIENT_SECRET), never in config.yaml.
    google_client_id: str = ""
    poll_seconds: int = 120          # how often new mail is checked while connected
    fast_poll_seconds: int = 20      # while an application is paused on an emailed code
    lookback_days: int = 30          # how far back the first sync reads
    max_per_sync: int = 300          # messages listed per sync, at most

    @field_validator("client_id")
    @classmethod
    def _guid(cls, v: str) -> str:
        v = (v or "").strip()
        if v and not re.fullmatch(r"[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}", v):
            raise ValueError("the Application (client) ID is a GUID like 00000000-0000-0000-0000-000000000000")
        return v

    @field_validator("google_client_id")
    @classmethod
    def _google_id(cls, v: str) -> str:
        v = (v or "").strip()
        if v and not GOOGLE_CLIENT_ID.fullmatch(v):
            raise ValueError("the Google OAuth client ID looks like 123456789012-abc….apps.googleusercontent.com")
        return v

    @field_validator("tenant")
    @classmethod
    def _tenant(cls, v: str) -> str:
        v = (v or "organizations").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{1,99}", v):
            raise ValueError("tenant is organizations, consumers, common, a domain or a tenant ID")
        return v


class Settings(BaseModel):
    data_dir: str = "data"
    profile_path: str = "data/profile.yaml"
    candidate_facts_path: str = "data/candidate.yaml"   # facts you stated that the resume does not cover
    db_path: str = "data/internpilot.db"   # a file path (SQLite) or a SQLAlchemy URL (PostgreSQL)
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = 8765
    # Extra Host names the dashboard answers to besides localhost (e.g. a Docker service name). Keep it local.
    dashboard_allowed_hosts: list[str] = Field(default_factory=list)
    # The site's address when it runs on a server (https://...). Set, the dashboard requires signing in with a
    # password and an authenticator code instead of trusting whoever can reach it (see dashboard/auth.py).
    public_url: str | None = None
    discovery: DiscoveryConfig = Field(default_factory=DiscoveryConfig)
    targets: TargetsConfig = Field(default_factory=TargetsConfig)
    matching: MatchingConfig = Field(default_factory=MatchingConfig)
    application: ApplicationConfig = Field(default_factory=ApplicationConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    mail: MailConfig = Field(default_factory=MailConfig)
    # Where these settings were loaded from (the dashboard writes changes back there), and switches forced on
    # the command line or by environment (e.g. --dry-run), which a reload must never undo.
    config_path: str | None = Field(default=None, exclude=True)
    forced: dict[str, object] = Field(default_factory=dict, exclude=True)

    def apply_forced(self) -> Settings:
        if self.forced.get("dry_run"):
            self.application.dry_run = True
        if self.forced.get("llm_off"):
            self.llm.provider = "none"
        from .tenant import apply_caps

        apply_caps(self)  # a beta user's limits (multi-user gateway); nothing without INTERNPILOT_TENANT_POLICY
        return self

    # ---- derived paths -------------------------------------------------
    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def receipts_dir(self) -> Path:
        p = self.data_path / "receipts"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def storage_state_path(self) -> Path:
        return self.data_path / "storage_state.json"

    @property
    def stop_file(self) -> Path:
        return self.data_path / "STOP"


def load_settings(path: str | os.PathLike | None = None) -> Settings:
    """Load settings from YAML (default: $INTERNPILOT_CONFIG or ./config.yaml)."""
    path = path or os.environ.get("INTERNPILOT_CONFIG") or "config.yaml"
    data: dict = {}
    if Path(path).exists():
        data = yaml.safe_load(Path(path).read_text()) or {}
    s = Settings.model_validate(data)
    s.config_path = str(path)
    # Environment overrides for the switches people flip most.
    if os.environ.get("INTERNPILOT_DRY_RUN") in {"0", "false", "False"}:
        s.application.dry_run = False
    if os.environ.get("INTERNPILOT_DRY_RUN") in {"1", "true", "True"}:
        s.forced["dry_run"] = True
    if os.environ.get("INTERNPILOT_LLM", "").lower() in {"none", "off", "0", "false"}:
        s.forced["llm_off"] = True
    s.apply_forced()
    # The server's AI provider (gateway .env): which profile in inference/models.yaml serves every tier, and which
    # one takes over when it is down. One setting switches every agent; their config's llm section is locked.
    prof = os.environ.get("INTERNPILOT_LLM_PROFILE", "").strip().lower()
    if prof in PROVIDER_PROFILES:
        s.llm.profile = prof
        s.llm.tiers = {}
        # A route that names a model pins a purpose to one provider; keep only routes that name a tier.
        s.llm.routes = {k: v for k, v in s.llm.routes.items() if v in ("fast", "mid", "capable")}
    fail = os.environ.get("INTERNPILOT_LLM_FAILOVER", "").strip().lower()
    if fail in PROVIDER_PROFILES and fail != s.llm.profile:
        s.llm.failover_profile = fail
    if os.environ.get("INTERNPILOT_DATABASE_URL"):  # e.g. postgresql+psycopg://user@host/internpilot
        s.db_path = os.environ["INTERNPILOT_DATABASE_URL"]
    if os.environ.get("INTERNPILOT_OUTLOOK_CLIENT_ID"):
        s.mail.client_id = os.environ["INTERNPILOT_OUTLOOK_CLIENT_ID"]
    if os.environ.get("INTERNPILOT_GMAIL_CLIENT_ID"):
        s.mail = MailConfig.model_validate({**s.mail.model_dump(), "provider": "gmail",
                                            "google_client_id": os.environ["INTERNPILOT_GMAIL_CLIENT_ID"]})
    if os.environ.get("INTERNPILOT_OUTLOOK_TENANT"):
        s.mail = MailConfig.model_validate({**s.mail.model_dump(), "tenant": os.environ["INTERNPILOT_OUTLOOK_TENANT"]})
    if os.environ.get("INTERNPILOT_DASHBOARD_HOST"):
        s.dashboard_host = os.environ["INTERNPILOT_DASHBOARD_HOST"]
    if os.environ.get("INTERNPILOT_PUBLIC_URL"):
        s.public_url = os.environ["INTERNPILOT_PUBLIC_URL"].strip().rstrip("/") or None
    if os.environ.get("INTERNPILOT_DASHBOARD_PORT"):
        s.dashboard_port = int(os.environ["INTERNPILOT_DASHBOARD_PORT"])
    if os.environ.get("INTERNPILOT_CATALOG_DB"):  # multi-user: listings come from the shared catalog
        s.discovery.catalog_db = os.environ["INTERNPILOT_CATALOG_DB"]
    s.apply_forced()
    return s

"""Phase 2: model routing, exact-match cache, semantic answer cache, accounting, prompt compression."""
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from internpilot.agents.matching import MatchingAgent, ScoreResult
from internpilot.agents.responses import ResponseAgent
from internpilot.config import LLMConfig
from internpilot.llm import CURRENT_JOB, LLM
from internpilot.models import Job, JobStatus, PendingQuestion
from internpilot.rag.compress import relevant_excerpt, requirements_excerpt

POSTING = (
    "About us\nWe are a fast-growing company reinventing logistics with robots. Our culture values ownership.\n"
    "What you'll do\nBuild Python services for robot fleet telemetry. Write firmware tests in C.\n"
    "Requirements\n- Pursuing a BS in Computer Science or Computer Engineering\n- Must graduate before Summer 2028\n"
    "- Must be a U.S. citizen due to export controls\n- Experience with Linux and Git\n"
    "Benefits include 401(k) matching and catered lunches.\nWe are an equal opportunity employer and consider "
    "qualified applicants regardless of race, age, sex.\nThe hourly range for this role is $45-$55.\n"
) + "Our mission statement is long. " * 120


class _Resp(SimpleNamespace):
    pass


class StubClient:
    """Mimics the parts of the Anthropic SDK the wrapper uses; records every request."""

    def __init__(self):
        self.calls = []
        outer = self

        class Messages:
            def create(self, **kw):
                outer.calls.append(kw)
                return _Resp(model=kw["model"], stop_reason="end_turn",
                             usage=SimpleNamespace(input_tokens=1000, output_tokens=100),
                             content=[SimpleNamespace(type="text", text="An answer.")])

            def parse(self, **kw):
                outer.calls.append(kw)
                return _Resp(model=kw["model"], stop_reason="end_turn", parsed_output=kw["output_format"](ok=True),
                             usage=SimpleNamespace(input_tokens=1000, output_tokens=100))

        self.beta = SimpleNamespace(messages=Messages())


class Out(BaseModel):
    ok: bool


@pytest.fixture
def llm(db):
    cfg = LLMConfig()
    x = LLM(LLMConfig(provider="none"), db)
    x.cfg = cfg
    x._client = StubClient()
    x._anthropic = SimpleNamespace(APIConnectionError=OSError, RateLimitError=OSError, InternalServerError=OSError,
                                   APIStatusError=OSError)
    return x


def test_routing_prices_and_fallback_flags(llm, db):
    assert llm.model_for("matching") == "claude-haiku-5-5"
    assert llm.model_for("response") == "claude-opus-5-5"
    llm.structured("matching", "review this", Out)
    llm.text("response", "write this")
    haiku, opus = llm._client.calls
    assert haiku["model"] == "claude-haiku-5-5" and "fallbacks" not in haiku   # no server fallback for Haiku
    assert opus["model"] == "claude-opus-5-5" and opus["fallbacks"] == "default"
    u = db.usage_summary()["by_model"]
    assert u["claude-haiku-5-5"]["usd"] == pytest.approx(1000 / 1e6 * 0.10 + 100 / 1e6 * 0.50)
    assert u["claude-opus-5-5"]["usd"] == pytest.approx(1000 / 1e6 * 4.0 + 100 / 1e6 * 20.0)


def test_exact_cache_costs_nothing_on_repeat(llm, db):
    assert llm.text("response", "same prompt") == llm.text("response", "same prompt")
    assert len(llm._client.calls) == 1
    s = db.usage_summary()
    assert s["by_purpose"]["response"]["cache_hits"] == 1 and s["cache_hit_rate"] == 0.5
    llm.cfg.cache = False
    llm.text("response", "same prompt")
    assert len(llm._client.calls) == 2


def test_usage_is_attributed_to_the_application(llm, db):
    tok = CURRENT_JOB.set("job-123")
    try:
        llm.text("response", "attributed")
    finally:
        CURRENT_JOB.reset(tok)
    row = db._all("SELECT job_id, session_id FROM llm_usage ORDER BY id DESC LIMIT 1")[0]
    assert row["job_id"] == "job-123" and row["session_id"]


def test_semantic_answer_cache_scopes(llm, db, profile_agent):
    ra = ResponseAgent(profile_agent, db, llm)
    a = Job(source="t", company="Acme", title="Software Intern", description=POSTING, apply_url="https://a/1")
    b = Job(source="t", company="Bolt", title="Firmware Intern", description=POSTING, apply_url="https://b/1")
    general = "Describe a technical challenge you solved and how you approached it."
    assert ra.answer_open(general, a)
    n = len(llm._client.calls)
    # The same kind of question about the candidate, at another company: reused, no LLM call.
    assert ra.answer_open("Describe a technical challenge you solved, and how you approached it", b)
    assert len(llm._client.calls) == n
    # Company-specific questions are never reused across companies.
    ra.answer_open("Why do you want to work at Acme?", a)
    n = len(llm._client.calls)
    ra.answer_open("Why do you want to work at Bolt?", b)
    assert len(llm._client.calls) == n + 1


def test_requirements_excerpt_keeps_requirements_and_drops_boilerplate():
    e = requirements_excerpt(POSTING)
    assert "Must graduate before Summer 2028" in e and "U.S. citizen" in e and "Linux" in e
    assert "401(k)" not in e and "equal opportunity" not in e and "hourly range" not in e
    assert len(e) < len(POSTING) / 4


def test_relevant_excerpt_is_bounded_and_on_topic():
    e = relevant_excerpt(POSTING, "Why are you interested in robot fleet telemetry with Python?", 600)
    assert len(e) <= 700 and "telemetry" in e


def test_review_prompt_is_smaller_when_compressed(settings, db, profile_agent):
    m = MatchingAgent(settings, db, profile_agent, llm=None)
    j = Job(source="t", company="Acme", title="Software Intern", description=POSTING, apply_url="https://a/2")
    r = ScoreResult(70.0, {"skills": 20.0})
    full, comp = m.review_prompt(j, r, compress=False), m.review_prompt(j, r, compress=True)
    assert len(comp) < len(full) * 0.6 and "Must graduate before Summer 2028" in comp


def test_recheck_dismisses_questions_for_ineligible_jobs(settings, db, profile_agent):
    m = MatchingAgent(settings, db, profile_agent, llm=None)
    j = Job(source="t", company="Pal", title="Software Engineer, Internship", location="New York, NY",
            description=POSTING.replace("Must graduate before Summer 2028", "Must be planning on graduating in 2028"),
            apply_url="https://p/1")
    j.status = JobStatus.NEEDS_INPUT
    db.save_job(j)
    db.add_question(PendingQuestion(job_id=j.id, question="What languages do you speak?", field_type="text"))
    m.recheck_queued()
    assert db.get_job(j.id).status == JobStatus.REJECTED and db.open_question_count(j.id) == 0


# ───────── retired model vs no credit vs bad key (the retired Sonnet 4 id returned 404 in December 2026) ─────────
class _StatusError(Exception):
    def __init__(self, status, etype, message):
        super().__init__(message)
        self.status_code, self.message = status, message
        self.body = {"type": "error", "error": {"type": etype, "message": message}}


def _llm_raising(llm, exc):
    class Boom:
        def create(self, **kw):
            raise exc

        def parse(self, **kw):
            raise exc

    llm._client.beta = SimpleNamespace(messages=Boom())
    llm._anthropic = SimpleNamespace(APIConnectionError=ConnectionError, RateLimitError=TimeoutError,
                                     InternalServerError=MemoryError, APIStatusError=_StatusError)
    return llm


def test_retired_model_raises_a_config_error_naming_the_model(llm):
    from internpilot.llm import LLMConfigError, LLMUnavailable

    _llm_raising(llm, _StatusError(404, "not_found_error", "model: claude-sonnet-4-20250514"))
    llm.cfg.model = "claude-sonnet-4-20250514"
    with pytest.raises(LLMConfigError) as ei:
        llm.text("response", "write this")
    assert isinstance(ei.value, LLMUnavailable)                    # existing callers keep their deterministic fallback
    assert "claude-sonnet-4-20250514" in str(ei.value) and "INTERNPILOT_MODEL" in str(ei.value)
    assert any("claude-sonnet-4-20250514" in p for p in llm.problems.values())


def test_no_credit_is_a_billing_error_not_a_model_error(llm):
    from internpilot.llm import LLMBillingError, LLMConfigError

    _llm_raising(llm, _StatusError(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API."))
    with pytest.raises(LLMBillingError) as ei:
        llm.structured("matching", "review this", Out)
    assert not isinstance(ei.value, LLMConfigError) and "credit" in str(ei.value)
    assert list(llm.problems) == ["billing:"]


def test_bad_key_and_ordinary_errors_are_distinct(llm):
    from internpilot.llm import LLMConfigError, LLMBillingError

    _llm_raising(llm, _StatusError(401, "authentication_error", "invalid x-api-key"))
    with pytest.raises(LLMConfigError, match="rejected the API key"):
        llm.text("response", "x")
    _llm_raising(llm, _StatusError(400, "invalid_request_error", "max_tokens too large"))
    with pytest.raises(Exception) as ei:
        llm.text("response", "y")
    assert type(ei.value).__name__ == "LLMUnavailable" and "400" in str(ei.value)


def test_success_clears_problems_and_check_models_flags_a_retired_id(llm):
    llm.problems["model_not_found:claude-opus-5-5"] = "stale"
    llm.problems["billing:"] = "stale"
    llm.text("response", "fresh prompt")
    assert llm.problems == {}

    class Models:
        def retrieve(self, m):
            if m == "claude-opus-5-5":
                raise _StatusError(404, "not_found_error", f"model: {m}")

    llm._client.models = Models()
    llm._anthropic = SimpleNamespace(APIStatusError=_StatusError)
    problems = llm.check_models(max_age_s=0)
    assert len(problems) == 1 and "claude-opus-5-5" in problems[0]
    llm._client.models = SimpleNamespace(retrieve=lambda m: (_ for _ in ()).throw(OSError("offline")))
    assert llm.check_models(max_age_s=0) == problems               # offline is not a configuration problem


def test_models_are_configurable_by_environment(monkeypatch, tmp_path):
    from internpilot.config import load_settings

    monkeypatch.setenv("INTERNPILOT_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("INTERNPILOT_FAST_MODEL", "claude-haiku-5-5")
    s = load_settings(tmp_path / "missing.yaml")
    assert (s.llm.model, s.llm.fast_model) == ("claude-sonnet-5-5", "claude-haiku-5-5")
    monkeypatch.delenv("INTERNPILOT_MODEL"); monkeypatch.delenv("INTERNPILOT_FAST_MODEL")
    s = load_settings(tmp_path / "missing.yaml")
    assert (s.llm.model, s.llm.fast_model) == ("claude-opus-5-5", "claude-haiku-5-5")

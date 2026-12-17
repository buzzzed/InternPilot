"""One server setting picks the AI provider for every managed agent (OpenAI and Gemini, not only Anthropic)."""
from internpilot.config import load_settings


def test_profile_and_failover_come_from_the_server_environment(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("llm:\n  routes: {essay: claude-opus-5-5, classify: fast}\n  tiers: {2: claude-sonnet-5-5}\n")
    monkeypatch.setenv("INTERNPILOT_LLM_PROFILE", "openai")
    monkeypatch.setenv("INTERNPILOT_LLM_FAILOVER", "gemini")
    s = load_settings(cfg)
    assert s.llm.profile == "openai" and s.llm.failover_profile == "gemini"
    assert s.llm.tiers == {} and s.llm.routes == {"classify": "fast"}   # nothing pinned to the old provider
    monkeypatch.setenv("INTERNPILOT_LLM_PROFILE", "made-up")
    monkeypatch.delenv("INTERNPILOT_LLM_FAILOVER")
    s = load_settings(cfg)
    assert s.llm.profile == "anthropic" and s.llm.routes["essay"] == "claude-opus-5-5"


def test_router_serves_every_tier_from_the_chosen_provider(tmp_path, monkeypatch):
    from internpilot.inference.registry import Registry
    from internpilot.inference.router import Router

    reg = Registry()
    for prof, provider in (("openai", "openai"), ("gemini", "gemini")):
        r = Router(reg, prof, {}, {}, 0.0)
        assert {reg.get(m).provider for m in r.tiers.values()} == {provider}

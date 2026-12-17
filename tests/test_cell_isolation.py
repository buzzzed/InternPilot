"""Gateway-managed files and subprocess settings use synthetic folders and values."""
import os

import pytest

from internpilot.browser import chromium_env
from internpilot.gateway.cells import CellManager, _child_env


@pytest.mark.parametrize("link", ["users", "account", "config.yaml", "agent.log", "internpilot.db", "secrets.enc"])
def test_refuse_linked_account_paths(tmp_path, link):
    manager = CellManager(tmp_path, None, None, None)
    peer = manager.provision("peer")
    target = peer / "config.yaml"
    original = target.read_bytes()
    if link == "users":
        manager.users_dir.rename(tmp_path / "other")
        manager.users_dir.symlink_to(tmp_path / "other", target_is_directory=True)
    elif link == "account":
        manager.folder("account").symlink_to(peer, target_is_directory=True)
    else:
        d = manager.folder("account")
        d.mkdir()
        (d / link).symlink_to(target)
    with pytest.raises(ValueError, match="linked|unsafe"):
        manager.provision("account")
    assert target.read_bytes() == original


def test_gateway_and_agent_credentials_do_not_reach_browsers(tmp_path, monkeypatch):
    for key in ("INTERNPILOT_SMTP_PASSWORD", "INTERNPILOT_SECRET_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                "GEMINI_API_KEY", "UNKNOWN_KEY", "INTERNPILOT_GATEWAY_SECRET", "PYTHONPATH",
                "INTERNPILOT_STRIPE_SECRET_KEY", "STRIPE_SECRET_KEY"):
        monkeypatch.setenv(key, "synthetic")
    monkeypatch.setenv("DISPLAY", ":99")
    for agent in (True, False):
        env = _child_env(tmp_path, agent=agent)
        assert env["HOME"] == str(tmp_path) and env["PYTHONNOUSERSITE"] == "1"
        provider_keys = {"ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"}
        assert {k for k, value in env.items() if value == "synthetic"} == (provider_keys if agent else set())
    browser = chromium_env()
    assert browser["DISPLAY"] == os.environ["DISPLAY"]
    assert "synthetic" not in browser.values()
    monkeypatch.delenv("INTERNPILOT_GATEWAY_SECRET")
    assert chromium_env() is None

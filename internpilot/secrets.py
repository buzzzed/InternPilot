"""API keys from the environment or the macOS Keychain.

A background service started by launchd does not read your shell profile, so `ANTHROPIC_API_KEY` set in
~/.zshrc is invisible to it. `internpilot set-api-key` stores the key in the login Keychain instead; the
environment variable still wins when it is set. The key is never written to a file or a log."""
from __future__ import annotations

import os

SERVICE = "InternPilot"
ANTHROPIC = "anthropic_api_key"


def anthropic_key() -> str | None:
    if v := os.environ.get("ANTHROPIC_API_KEY"):
        return v
    try:
        import keyring

        return keyring.get_password(SERVICE, ANTHROPIC) or None
    except Exception:  # noqa: BLE001 - no keychain (Linux CI, containers)
        return None


def key_source() -> str:
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "environment"
    return "keychain" if anthropic_key() else "none"


def store_anthropic_key(value: str) -> None:
    import keyring

    keyring.set_password(SERVICE, ANTHROPIC, value.strip())

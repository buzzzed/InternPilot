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


def get_secret(env: str, account: str) -> str | None:
    """Any other API key the user configured (for example Hunter.io for Outreach): environment first, then Keychain."""
    if v := os.environ.get(env):
        return v
    try:
        import keyring

        return keyring.get_password(SERVICE, account) or None
    except Exception:  # noqa: BLE001
        return None


def keychain_get(account: str) -> str | None:
    """A value only ever kept in the Keychain (never read from the environment), e.g. the Outlook refresh token."""
    try:
        import keyring

        return keyring.get_password(SERVICE, account) or None
    except Exception:  # noqa: BLE001
        return None


def store_secret(account: str, value: str) -> None:
    import keyring

    keyring.set_password(SERVICE, account, value.strip())


def delete_secret(account: str) -> None:
    import keyring

    try:
        keyring.delete_password(SERVICE, account)
    except keyring.errors.PasswordDeleteError:
        pass

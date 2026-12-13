"""Playwright browser lifecycle with persistent sessions.

Sessions (cookies + local storage) persist in data/storage_state.json, so a
portal you sign in to once stays signed in. Credentials, when you choose to
store any, live in the OS keychain via `keyring`, never in files.
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any

KEYRING_SERVICE = "InternPilot"


def chromium_env() -> dict[str, str] | None:
    """Keep cell credentials out of Chromium. Personal installations retain their normal host settings."""
    if not os.environ.get("INTERNPILOT_GATEWAY_SECRET"):
        return None
    allowed = ("PATH", "HOME", "DISPLAY", "XAUTHORITY", "TMPDIR", "LANG", "LC_ALL", "TZ", "SYSTEMROOT")
    return {k: os.environ[k] for k in allowed if k in os.environ}


class BrowserManager:
    def __init__(self, storage_state: Path, headless: bool = True, timeout_ms: int = 30_000):
        self.storage_state = Path(storage_state)
        self.headless = headless
        self.timeout_ms = timeout_ms
        self._pw: Any = None  # playwright.sync_api.Playwright, started lazily
        self._browser: Any = None

    def start(self) -> None:
        if self._browser:
            return
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless, env=chromium_env())

    def stop(self) -> None:
        with contextlib.suppress(Exception):
            if self._browser:
                self._browser.close()
        with contextlib.suppress(Exception):
            if self._pw:
                self._pw.stop()
        self._browser = self._pw = None

    def new_context(self):
        self.start()
        kw = {"viewport": {"width": 1280, "height": 900}, "locale": "en-US"}
        if self.storage_state.exists():
            kw["storage_state"] = str(self.storage_state)
        ctx = self._browser.new_context(**kw)
        ctx.set_default_timeout(self.timeout_ms)
        return ctx

    def save_state(self, ctx) -> None:
        self.storage_state.parent.mkdir(parents=True, exist_ok=True)
        ctx.storage_state(path=str(self.storage_state))

    @contextlib.contextmanager
    def context(self):
        ctx = self.new_context()
        try:
            yield ctx
        finally:
            with contextlib.suppress(Exception):
                self.save_state(ctx)
            ctx.close()


def get_credential(domain: str) -> tuple[str, str] | None:
    try:
        import keyring

        raw = keyring.get_password(KEYRING_SERVICE, domain)
        if not raw:
            return None
        d = json.loads(raw)
        return d["username"], d["password"]
    except Exception:  # noqa: BLE001 - keychain unavailable
        return None


def set_credential(domain: str, username: str, password: str) -> None:
    import keyring

    keyring.set_password(KEYRING_SERVICE, domain, json.dumps({"username": username, "password": password}))


from .manager import AsyncBrowserManager  # noqa: E402

__all__ = ["AsyncBrowserManager", "BrowserManager", "get_credential", "set_credential"]

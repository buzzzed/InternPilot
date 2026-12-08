"""API keys from the environment or the macOS Keychain.

A background service started by launchd does not read your shell profile, so `ANTHROPIC_API_KEY` set in
~/.zshrc is invisible to it. `internpilot set-api-key` stores the key in the login Keychain instead; the
environment variable still wins when it is set. The key is never written to a file or a log."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

SERVICE = "InternPilot"
ANTHROPIC = "anthropic_api_key"
SECRET_KEY_ENV = "INTERNPILOT_SECRET_KEY"      # a Fernet key (on a server: only in the root-owned .env file)
SECRETS_FILE_ENV = "INTERNPILOT_SECRETS_FILE"  # default: data/secrets.enc


def _encrypted_backend_class() -> type:
    import keyring.backend

    class EncryptedFileKeyring(keyring.backend.KeyringBackend):
        """The Keychain's stand-in on a server: every secret in one file, encrypted (Fernet: AES-128-CBC +
        HMAC-SHA256) with a key that lives only in the environment. Backups of the data directory therefore
        carry the secrets only in encrypted form."""

        priority = 20

        def __init__(self, path: Path, key: str) -> None:
            super().__init__()
            from cryptography.fernet import Fernet

            self.path, self.fernet, self.lock = path, Fernet(key.encode()), threading.Lock()

        def _load(self) -> dict[str, dict[str, str]]:
            try:
                return json.loads(self.fernet.decrypt(self.path.read_bytes()))
            except FileNotFoundError:
                return {}

        def _save(self, data: dict[str, Any]) -> None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".secrets.")
            with os.fdopen(fd, "wb") as f:
                f.write(self.fernet.encrypt(json.dumps(data).encode()))
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)

        def get_password(self, service: str, username: str) -> str | None:
            with self.lock:
                return self._load().get(service, {}).get(username)

        def set_password(self, service: str, username: str, password: str) -> None:
            with self.lock:
                data = self._load()
                data.setdefault(service, {})[username] = password
                self._save(data)

        def delete_password(self, service: str, username: str) -> None:
            from keyring.errors import PasswordDeleteError

            with self.lock:
                data = self._load()
                if username not in data.get(service, {}):
                    raise PasswordDeleteError(username)
                del data[service][username]
                self._save(data)

    return EncryptedFileKeyring


def install_backend(data_dir: str | Path = "data") -> bool:
    """Use the encrypted file instead of the OS keychain when INTERNPILOT_SECRET_KEY is set (the cloud server).
    Every keyring call in the app then reads and writes that file. Returns whether it was installed."""
    key = os.environ.get(SECRET_KEY_ENV)
    if not key:
        return False
    import keyring

    path = Path(os.environ.get(SECRETS_FILE_ENV) or Path(data_dir) / "secrets.enc")
    keyring.set_keyring(_encrypted_backend_class()(path, key))
    return True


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

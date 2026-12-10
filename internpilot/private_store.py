"""Encrypted storage for the most sensitive parts of a candidate profile.

Work authorization and voluntary self-identification (gender, race and ethnicity, veteran status, disability,
pronouns) never sit in profile.yaml in plain text. They live in ``private.enc`` next to it, encrypted with Fernet
(AES-128-CBC + HMAC-SHA256) under a key kept outside the data directory: the macOS Keychain locally, the
encrypted secrets file keyed by ``INTERNPILOT_SECRET_KEY`` on the server, or ``INTERNPILOT_PROFILE_KEY`` when set.
Backups of the data directory therefore carry these answers only in encrypted form.

Self-identification items each carry a policy the person chose:

* ``answer``  - use this value when an application asks the matching question,
* ``decline`` - always choose the decline / prefer-not-to-answer option,
* ``ask``     - leave it for the person on each application.

An item with no entry is "not provided" and is declined: nothing is ever assumed (no "not a veteran" default).
Self-identification is merged into the in-memory profile only for form filling. It is never part of the facts
block sent to a model, matching, recruiter research or cover letters.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

FILE = "private.enc"
KEY_ENV = "INTERNPILOT_PROFILE_KEY"
KEY_ACCOUNT = "profile_data_key"
SELF_ID_ITEMS = ("gender", "race", "hispanic_latino", "veteran", "disability", "pronouns")
POLICIES = ("answer", "decline", "ask")
_lock = threading.Lock()


def _key(create: bool) -> str | None:
    if v := os.environ.get(KEY_ENV):
        return v
    from . import secrets

    try:
        k = secrets.get_secret(KEY_ENV, KEY_ACCOUNT)
        if k or not create:
            return k
        from cryptography.fernet import Fernet

        k = Fernet.generate_key().decode()
        secrets.store_secret(KEY_ACCOUNT, k)
        return secrets.get_secret(KEY_ENV, KEY_ACCOUNT)  # read back: only trust a key that was really stored
    except Exception as e:  # noqa: BLE001 - no keychain and no server key: encryption unavailable
        log.warning("Profile encryption key unavailable: %s", type(e).__name__)
        return None


class PrivateStore:
    def __init__(self, path: Path, key: str):
        from cryptography.fernet import Fernet

        self.path = path
        self.fernet = Fernet(key.encode())

    @classmethod
    def for_profile(cls, profile_path: str | Path, create: bool = False) -> PrivateStore | None:
        """The store beside this profile, or None when no key can be had (then nothing private is stored)."""
        path = Path(profile_path).parent / FILE
        if not path.exists() and not create:
            return None
        key = _key(create=create)
        return cls(path, key) if key else None

    # ------------------------------------------------------------ raw read / write
    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.fernet.decrypt(self.path.read_bytes()))
        except FileNotFoundError:
            return {}
        return data if isinstance(data, dict) else {}

    def save(self, data: dict[str, Any]) -> None:
        blob = self.fernet.encrypt(json.dumps(data, sort_keys=True).encode())
        with _lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".private.")
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)

    def update(self, section: str, value: Any) -> dict[str, Any]:
        data = self.load()
        data[section] = value
        self.save(data)
        return data

    # ------------------------------------------------------------ views
    def work_authorization(self) -> dict[str, Any]:
        return dict(self.load().get("work_authorization") or {})

    def self_id(self) -> dict[str, dict[str, Any]]:
        out = {}
        for k, v in (self.load().get("self_id") or {}).items():
            if k in SELF_ID_ITEMS and isinstance(v, dict) and v.get("policy") in POLICIES:
                out[k] = {"value": v.get("value"), "policy": v["policy"]}
        return out

    def merge(self, raw: dict[str, Any]) -> dict[str, Any]:
        """profile.yaml's dict with the private sections filled in, ready for CandidateProfile."""
        raw = dict(raw)
        data = self.load()
        if data.get("work_authorization"):
            raw["work_authorization"] = {**(raw.get("work_authorization") or {}), **data["work_authorization"]}
        if "self_id" in data:
            raw["eeo"] = eeo_from_self_id(self.self_id())
        return raw


def eeo_from_self_id(items: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Only shared answers become values; "ask" items are listed so the form filler leaves them to the person."""
    eeo: dict[str, Any] = {"ask": []}
    for k, v in items.items():
        if v["policy"] == "answer" and v.get("value") not in (None, ""):
            eeo[k] = v["value"]
        elif v["policy"] == "ask":
            eeo["ask"].append(k)
    return eeo


def migrate(profile_path: str | Path) -> bool:
    """Move work authorization and self-identification out of a plain-text profile.yaml into the encrypted store.
    Values the person entered before are kept with policy "answer" (they gave them for applications). Returns
    whether anything moved. Without an encryption key nothing changes."""
    import yaml

    path = Path(profile_path)
    if not path.exists():
        return False
    raw = yaml.safe_load(path.read_text()) or {}
    wa, eeo = raw.get("work_authorization"), raw.get("eeo")
    pronouns = (raw.get("personal") or {}).get("pronouns")
    if not wa and not eeo and not pronouns:
        return False
    store = PrivateStore.for_profile(path, create=True)
    if store is None:
        return False
    data = store.load()
    if wa:
        wa = dict(wa)
        # The old single field meant "now or in the future" (the facts said so); keep that meaning explicit.
        if "needs_sponsorship" in wa and "needs_sponsorship_future" not in wa:
            wa["needs_sponsorship_future"] = wa["needs_sponsorship"]
        data["work_authorization"] = {**wa, **(data.get("work_authorization") or {})}
    items = dict(data.get("self_id") or {})
    for k, v in {**(eeo or {}), **({"pronouns": pronouns} if pronouns else {})}.items():
        if k in SELF_ID_ITEMS and v not in (None, "") and k not in items:
            items[k] = {"value": v, "policy": "answer"}
    data["self_id"] = items
    store.save(data)
    if store.load() != data:  # never drop the plain copy unless the encrypted one reads back
        return False
    raw.pop("work_authorization", None)
    raw.pop("eeo", None)
    if pronouns:
        raw["personal"].pop("pronouns", None)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".profile.")
    with os.fdopen(fd, "w") as f:
        f.write(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return True

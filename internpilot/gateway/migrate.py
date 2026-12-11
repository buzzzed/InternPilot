"""One-time move of the single-user server's data into the administrator's account.

Before the beta, the server held one person's data directly in data/ (database, profile, resume, receipts,
secrets.enc) with config.yaml beside it. The gateway keeps each account in data/users/<id>/. This moves the owner's
files there, re-encrypts their secrets file from the master key to the key derived for that account, copies their
discovery settings to the shared catalog, and records the id so the administrator created at /setup owns it.

Opt-in only (INTERNPILOT_MIGRATE_OWNER=1, set in deploy/compose.yml): a developer running the gateway on their own
Mac never has data moved. deploy.sh takes an encrypted backup before the new version starts, and rolls back to
it if the release fails. Files are moved (renamed), never deleted, and a rerun after an interruption finishes the
same move under the same id.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

import yaml

from .crypto import Keys
from .store import Store, new_id

log = logging.getLogger(__name__)

# What stays at the top of data/: the gateway's own files, the shared catalog and model cache, the accounts.
RESERVED = {"users", "catalog", "models", "logs", "gateway.db", "gateway.db-wal", "gateway.db-shm"}
LEGACY_MARKERS = ("internpilot.db", "profile.yaml", "secrets.enc")
SHARED_SECTIONS = ("discovery", "targets")


def legacy_present(root: Path) -> bool:
    return any((root / m).exists() for m in LEGACY_MARKERS)


def migrate_owner(root: Path, legacy_config: Path, store: Store, keys: Keys, master_key: str) -> str | None:
    """Returns the owner's account id, or None when there is nothing to move."""
    if done := store.get_kv("owner_user_id"):
        return done
    if not legacy_present(root):
        return None
    uid = store.get_kv("owner_migration_id") or new_id()
    store.set_kv("owner_migration_id", uid)  # a rerun after an interruption continues under the same id
    dest = root / "users" / uid
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)

    secrets_src = root / "secrets.enc"
    if secrets_src.exists():
        _reencrypt(secrets_src, dest / "secrets.enc", master_key, keys.agent_key(uid))
        secrets_src.rename(dest / "secrets.enc.master-key")  # the original, kept (moved, not deleted)
    moved = 0
    for item in sorted(root.iterdir()):
        if item.name in RESERVED or item.name == "secrets.enc":
            continue
        target = dest / item.name
        if target.exists():
            continue
        item.rename(target)
        moved += 1

    cfg: dict[str, Any] = {}
    if legacy_config.is_file():
        cfg = yaml.safe_load(legacy_config.read_text()) or {}
        if not (dest / "config.yaml").exists():
            shutil.copy2(legacy_config, dest / "config.yaml")  # the gateway pins its paths to the new folder
            (dest / "config.yaml").chmod(0o600)
    shared = {k: cfg[k] for k in SHARED_SECTIONS if k in cfg}
    if shared:
        cat = root / "catalog"
        cat.mkdir(mode=0o700, parents=True, exist_ok=True)
        cat_cfg = cat / "config.yaml"
        data = (yaml.safe_load(cat_cfg.read_text()) if cat_cfg.exists() else None) or {}
        data.update(shared)
        data.get("discovery", {}).pop("catalog_db", None)
        cat_cfg.write_text(yaml.safe_dump(data, sort_keys=False))
        cat_cfg.chmod(0o600)

    store.set_kv("owner_user_id", uid)
    store.audit("system", "owner_data_migrated", detail={"items": moved})
    log.info("Moved the owner's data into an account folder (%d items); create the administrator at /setup", moved)
    return uid


def _reencrypt(src: Path, dst: Path, old_key: str, new_key: str) -> None:
    from cryptography.fernet import Fernet

    plain = Fernet(old_key.encode()).decrypt(src.read_bytes())
    tmp = dst.with_suffix(".tmp")
    tmp.write_bytes(Fernet(new_key.encode()).encrypt(plain))
    tmp.chmod(0o600)
    tmp.replace(dst)

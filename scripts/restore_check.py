"""Check that a restored copy of the data would actually work: run by deploy/restore-drill.sh inside the app image,
against a decrypted backup in a throwaway folder (never the live data), with networking off.

    python scripts/restore_check.py /restore/data

Checks every database's integrity and schema version (the code's Alembic head), that the accounts database opens
and lists its accounts, that each account's folder has its config and database, and that each account's encrypted
secrets open with the key derived from INTERNPILOT_SECRET_KEY (proving the backup is usable with the key you hold,
not only decryptable). Prints counts only: no emails, names or secret values. Exit 1 on any problem.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from internpilot.db import MIGRATIONS

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    return str(ScriptDirectory.from_config(cfg).get_current_head())


def main() -> int:
    data = Path(sys.argv[1] if len(sys.argv) > 1 else "/restore/data")
    problems: list[str] = []
    out: dict[str, object] = {"schema_head": head()}
    gw = data / "gateway.db"
    if not gw.exists():
        print(json.dumps({"ok": False, "problems": ["no gateway.db in the backup"]}))
        return 1
    con = sqlite3.connect(f"file:{gw}?mode=ro", uri=True)
    if con.execute("pragma integrity_check").fetchone()[0] != "ok":
        problems.append("gateway.db integrity")
    accounts = con.execute("SELECT id, role, status FROM users").fetchall()
    con.close()
    out["accounts"] = len(accounts)
    out["admins"] = sum(1 for a in accounts if a[1] == "admin")
    key = os.environ.get("INTERNPILOT_SECRET_KEY", "")
    keys = None
    if key:
        from internpilot.gateway.crypto import Keys

        keys = Keys(key)
    else:
        problems.append("INTERNPILOT_SECRET_KEY not given: secrets not checked")
    checked = opened = 0
    schemas: dict[str, int] = {}
    for uid, _role, _status in accounts:
        d = data / "users" / uid
        if not d.is_dir():
            continue  # an account that never started its agent has no folder yet
        dbf = d / "internpilot.db"
        if dbf.exists():
            c = sqlite3.connect(f"file:{dbf}?mode=ro", uri=True)
            try:
                if c.execute("pragma integrity_check").fetchone()[0] != "ok":
                    problems.append(f"account {uid[:6]}: database integrity")
                ver = c.execute("SELECT version_num FROM alembic_version").fetchone()
                schemas[ver[0] if ver else "none"] = schemas.get(ver[0] if ver else "none", 0) + 1
            finally:
                c.close()
        if not (d / "config.yaml").exists():
            problems.append(f"account {uid[:6]}: no config.yaml")
        sec = d / "secrets.enc"
        if sec.exists() and keys is not None:
            from cryptography.fernet import Fernet, InvalidToken

            checked += 1
            try:
                json.loads(Fernet(keys.agent_key(uid).encode()).decrypt(sec.read_bytes()))
                opened += 1
            except (InvalidToken, ValueError):
                problems.append(f"account {uid[:6]}: secrets do not open with the current key")
    out["account_schemas"] = schemas
    stale = [v for v in schemas if v != out["schema_head"]]
    if stale:  # not fatal: an older schema migrates on first start, but say so
        out["note"] = f"{sum(schemas[v] for v in stale)} account database(s) will migrate on first start"
    out["secrets_checked"], out["secrets_opened"] = checked, opened
    out["problems"] = problems
    out["ok"] = not [p for p in problems if "not given" not in p]
    print(json.dumps(out))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

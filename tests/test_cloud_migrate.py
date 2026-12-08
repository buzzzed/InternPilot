"""scripts/cloud_migrate.py end to end against a pretend server folder (synthetic data, no network, no Keychain)."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest
import yaml
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def migrate(monkeypatch, db_url):
    if "://" in db_url:
        pytest.skip("migrates a local SQLite database (the PostgreSQL run has none)")
    sys.path.insert(0, str(ROOT / "scripts"))
    import cloud_migrate

    yield cloud_migrate
    sys.path.remove(str(ROOT / "scripts"))


def test_migration_copies_verifies_and_never_goes_live(container, tmp_path, monkeypatch, migrate):
    c = container
    from internpilot.models import Job

    c.db.save_job(Job(source="test", external_id="1", company="Example Robotics", title="Intern", apply_url="https://x"))
    data = c.settings.data_path
    (data / "receipts").mkdir(exist_ok=True)
    (data / "receipts" / "r1.png").write_bytes(b"\x89PNG fake")
    (data / "backups").mkdir(exist_ok=True)
    (data / "backups" / "old.db").write_bytes(b"not copied")
    (data / ".dashboard_secret").write_text("local only")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump({"data_dir": str(data), "profile_path": str(data / "profile.yaml"),
                                   "db_path": c.settings.db_path,
                                   "application": {"dry_run": False, "auto_submit": True}}))

    server = tmp_path / "server"
    (server / "data").mkdir(parents=True)
    key = Fernet.generate_key().decode()
    (server / ".env").write_text(f"INTERNPILOT_SECRET_KEY={key}\n")
    (server / ".backup_key").write_text("backup-passphrase\n")
    monkeypatch.setattr(migrate, "REMOTE", str(server))

    vault: dict[tuple[str, str], str] = {("InternPilot", "anthropic_api_key"): "sk-ant-test",
                                         ("InternPilot", "gmail_refresh_token"): "1//refresh"}
    import keyring

    monkeypatch.setattr(keyring, "get_password", lambda s, a: vault.get((s, a)))
    monkeypatch.setattr(keyring, "set_password", lambda s, a, v: vault.__setitem__((s, a), v))
    monkeypatch.setattr(sys, "argv", ["cloud_migrate.py", "local-test", "--config", str(cfg)])
    c.db.close()

    assert migrate.main() == 0

    # Everything arrived, verified; local-only state did not.
    assert (server / "data" / "profile.yaml").read_text() == (data / "profile.yaml").read_text()
    assert (server / "data" / "receipts" / "r1.png").exists()
    assert not (server / "data" / "backups").exists() and not (server / "data" / ".dashboard_secret").exists()
    with sqlite3.connect(server / "data" / "internpilot.db") as db:
        assert db.execute("select count(*) from jobs").fetchone()[0] == 1
    # Never live on arrival.
    moved = yaml.safe_load((server / "config.yaml").read_text())
    assert moved["application"]["dry_run"] is True and moved["application"]["auto_submit"] is False
    # Secrets are only in the encrypted file, readable with the server's key.
    raw = (server / "data" / "secrets.enc").read_bytes()
    assert b"sk-ant" not in raw and b"refresh" not in raw
    secrets = json.loads(Fernet(key.encode()).decrypt(raw))
    assert secrets["InternPilot"]["anthropic_api_key"] == "sk-ant-test"
    # The server's keys are kept on the Mac for disaster recovery; the incoming folder is cleaned up.
    assert vault[("InternPilot", "cloud_secret_key")] == key
    assert not (server / "incoming").exists()


def test_migration_refuses_to_overwrite_server_data(container, tmp_path, monkeypatch, migrate):
    c = container
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump({"data_dir": str(c.settings.data_path), "db_path": c.settings.db_path,
                                   "profile_path": str(c.settings.data_path / "profile.yaml")}))
    server = tmp_path / "server"
    (server / "data").mkdir(parents=True)
    (server / "data" / "internpilot.db").write_bytes(b"existing")
    (server / ".env").write_text(f"INTERNPILOT_SECRET_KEY={Fernet.generate_key().decode()}\n")
    (server / ".backup_key").write_text("k\n")
    monkeypatch.setattr(migrate, "REMOTE", str(server))
    import keyring

    monkeypatch.setattr(keyring, "get_password", lambda s, a: None)
    monkeypatch.setattr(keyring, "set_password", lambda s, a, v: None)
    monkeypatch.setattr(sys, "argv", ["cloud_migrate.py", "local-test", "--config", str(cfg)])
    c.db.close()
    with pytest.raises(SystemExit, match="already has data"):
        migrate.main()
    assert (server / "data" / "internpilot.db").read_bytes() == b"existing"

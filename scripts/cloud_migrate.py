"""Copy this Mac's InternPilot data to the cloud server, verified, without changing anything here.

    python scripts/cloud_migrate.py root@SERVER [--force]

What goes: the database (a consistent online copy, integrity-checked), profile.yaml, candidate.yaml, the resume,
candidate_kb.json, receipts, logos, generated cover letters, saved portal sessions, and config.yaml with live
submission switched OFF (dry_run on, auto_submit off) whatever it says here. Secrets in the Keychain (Anthropic
key, Gmail client secret and sign-in, Outreach keys) go into data/secrets.enc, encrypted with the server's key, and
never touch the server's disk in plain text. Logs, local backups and local-only tokens stay here.

Integrity: every file's SHA-256 and every table's row count are recorded before sending and checked on the server
before anything is moved into place. The server refuses to overwrite existing data unless --force is given (it
then keeps the old data in data.before-migration-<time>). Copies of the server's secret key and backup key are kept
in this Mac's Keychain (InternPilot / cloud_secret_key, cloud_backup_key) so the backups stay readable if the server
is ever lost.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from internpilot.secrets import SERVICE, _encrypted_backend_class  # noqa: E402

REMOTE = os.environ.get("INTERNPILOT_MIGRATE_REMOTE", "/srv/internpilot")  # the test points it at a folder
SKIP = {"backups", "logs", "eval", "agent.lock", ".dashboard_secret", ".extension_token", ".login.json",
        ".setup_token", "secrets.enc", "config.before-pause.yaml"}
SECRET_ACCOUNTS = ["anthropic_api_key", "gmail_client_secret", "gmail_refresh_token", "outlook_refresh_token",
                   "hunter_api_key", "brave_search_api_key"]


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ssh(host: str, command: str, stdin: bytes | None = None) -> str:
    argv = ["bash", "-c", command] if host == "local-test" else ["ssh", "-o", "BatchMode=yes", host, command]
    r = subprocess.run(argv, input=stdin, capture_output=True, check=False)
    if r.returncode != 0:
        raise SystemExit(f"ssh {host} failed: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout.decode()


def snapshot_db(src: Path, dst: Path) -> dict[str, int]:
    """Online backup (safe while the local agent runs), integrity check, row counts per table."""
    with sqlite3.connect(f"file:{src}?mode=ro", uri=True) as s, sqlite3.connect(dst) as d:
        s.backup(d)
    with sqlite3.connect(dst) as d:
        if (ok := d.execute("pragma integrity_check").fetchone()[0]) != "ok":
            raise SystemExit(f"local database failed its integrity check: {ok}")
        d.execute("pragma journal_mode=delete")
        tables = [r[0] for r in d.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
        return {t: d.execute(f'select count(*) from "{t}"').fetchone()[0] for t in tables}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host", help="root@SERVER")
    ap.add_argument("--force", action="store_true", help="replace data already on the server (it is kept aside)")
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    a = ap.parse_args()

    import keyring

    from internpilot.config import load_settings

    s = load_settings(a.config)
    data = s.data_path
    server_key = ssh(a.host, f"sed -n 's/^INTERNPILOT_SECRET_KEY=//p' {REMOTE}/.env").strip()
    backup_key = ssh(a.host, f"cat {REMOTE}/.backup_key").strip()
    if not server_key or not backup_key:
        raise SystemExit("the server isn't set up: run deploy/server-setup.sh first")

    with tempfile.TemporaryDirectory(prefix="internpilot-migrate-") as tmp:
        os.chmod(tmp, 0o700)
        stage = Path(tmp) / "stage"
        (stage / "data").mkdir(parents=True)

        # 1. the database
        db = Path(s.db_path) if "://" not in s.db_path else None
        if db is None or not db.exists():
            raise SystemExit(f"no local SQLite database at {s.db_path}")
        counts = snapshot_db(db, stage / "data" / "internpilot.db")

        # 2. files (everything in data/ but local-only state, logs, backups and old database copies)
        for item in sorted(data.iterdir()):
            if item.name in SKIP or item.name.startswith("internpilot") and ".db" in item.name or item.suffix == ".db":
                continue
            target = stage / "data" / item.name
            if item.is_dir():
                shutil.copytree(item, target, symlinks=False)
            elif item.is_file():
                shutil.copy2(item, target)

        # 3. config.yaml: never live on arrival
        cfg = yaml.safe_load(Path(a.config).read_text()) or {}
        app = cfg.setdefault("application", {})
        app.update({"dry_run": True, "auto_submit": False, "headless": True})
        (stage / "config.yaml").write_text("# Migrated from the Mac. Live submission is OFF until you switch it on.\n"
                                           + yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True))

        # 4. secrets: Keychain -> encrypted file readable only with the server's key
        store = _encrypted_backend_class()(stage / "data" / "secrets.enc", server_key)
        moved = []
        for account in SECRET_ACCOUNTS:
            if value := keyring.get_password(SERVICE, account):
                store.set_password(SERVICE, account, value)
                moved.append(account)

        # 5. manifest
        files = {str(p.relative_to(stage)): sha256(p) for p in sorted(stage.rglob("*")) if p.is_file()}
        manifest = {"files": files, "tables": counts, "secrets": moved}
        (Path(tmp) / "manifest.json").write_text(json.dumps(manifest))
        archive = Path(tmp) / "migration.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(stage, arcname="stage")
            tar.add(Path(tmp) / "manifest.json", arcname="manifest.json")
        size_mb = archive.stat().st_size / 1e6
        print(f"Prepared {len(files)} files, {sum(counts.values()):,} database rows in {len(counts)} tables, "
              f"{len(moved)} secrets ({size_mb:.0f} MB). Sending…")

        ssh(a.host, f"mkdir -p {REMOTE}/incoming && chmod 700 {REMOTE}/incoming && cat > {REMOTE}/incoming/migration.tar.gz",
            stdin=archive.read_bytes())
        out = ssh(a.host, f"python3 - {REMOTE} {'force' if a.force else 'safe'}", stdin=REMOTE_VERIFY.encode())
        print(out.strip())

    # Disaster recovery: the server's keys, kept in this Mac's Keychain too.
    keyring.set_password(SERVICE, "cloud_secret_key", server_key)
    keyring.set_password(SERVICE, "cloud_backup_key", backup_key)
    print("Kept copies of the server's secret key and backup key in this Mac's Keychain. Nothing here was changed.")
    return 0


REMOTE_VERIFY = r'''
import hashlib, json, os, shutil, sqlite3, subprocess, sys, tarfile, time
root, mode = sys.argv[1], sys.argv[2]
inc = os.path.join(root, "incoming")
x = os.path.join(inc, "x")
shutil.rmtree(x, ignore_errors=True)
with tarfile.open(os.path.join(inc, "migration.tar.gz")) as t:
    t.extractall(x, filter="data")
m = json.load(open(os.path.join(x, "manifest.json")))
stage = os.path.join(x, "stage")
bad = []
for rel, want in m["files"].items():
    h = hashlib.sha256(open(os.path.join(stage, rel), "rb").read()).hexdigest()
    if h != want:
        bad.append(rel)
db = sqlite3.connect(os.path.join(stage, "data", "internpilot.db"))
if db.execute("pragma integrity_check").fetchone()[0] != "ok":
    bad.append("internpilot.db integrity")
for table, n in m["tables"].items():
    got = db.execute(f'select count(*) from "{table}"').fetchone()[0]
    if got != n:
        bad.append(f"{table}: {got} rows, expected {n}")
db.close()
if bad:
    sys.exit("VERIFY FAILED, nothing was moved: " + "; ".join(bad[:10]))
data = os.path.join(root, "data")
if os.listdir(data):
    if mode != "force":
        sys.exit("The server already has data; nothing was moved. Run again with --force to replace it.")
    subprocess.run(["docker", "compose", "-f", os.path.join(root, "compose.yml"), "stop", "app"], cwd=root,
                   capture_output=True)
    os.rename(data, data + ".before-migration-" + time.strftime("%Y%m%d-%H%M%S"))
    os.mkdir(data, 0o700)
for name in os.listdir(os.path.join(stage, "data")):
    shutil.move(os.path.join(stage, "data", name), os.path.join(data, name))
shutil.copy(os.path.join(stage, "config.yaml"), os.path.join(root, "config.yaml"))
if os.geteuid() == 0:  # the container's user owns the data (the test runs unprivileged)
    for dirpath, dirs, files in os.walk(data):
        for n in dirs + files:
            os.chown(os.path.join(dirpath, n), 10001, 10001)
    os.chown(data, 10001, 10001)
    os.chown(os.path.join(root, "config.yaml"), 10001, 10001)
os.chmod(os.path.join(root, "config.yaml"), 0o600)
shutil.rmtree(inc)
print(f"Verified and installed: {len(m['files'])} files (SHA-256 match), "
      f"{sum(m['tables'].values()):,} rows in {len(m['tables'])} tables (counts match), "
      f"secrets: {', '.join(m['secrets']) or 'none'}.")
'''

if __name__ == "__main__":
    raise SystemExit(main())

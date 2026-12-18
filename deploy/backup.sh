#!/usr/bin/env bash
# Encrypted backup of everything InternPilot keeps: every account's database and the gateway's accounts database
# (consistent online copies, integrity-checked), profiles, resumes, receipts, encrypted secrets and config.yaml.
#   backup.sh nightly|pre-deploy|manual   -> /srv/internpilot/backups/<UTC time>-<label>.tar.gpg
#   backup.sh mark offsite_at|restore_drill_ok_at   record a copy taken off the server / a passed restore drill
# Every run records its result in data/.backup_status.json, which Admin -> Health reads (no secrets in it).
# Encrypted with AES-256 (gpg, symmetric) using /srv/internpilot/.backup_key, which is never inside a backup.
# Keeps the newest 14 nightly and 6 pre-deploy backups; manual ones are kept until removed.
set -euo pipefail
ROOT=/srv/internpilot
LABEL="${1:-manual}"
STATUS="$ROOT/data/.backup_status.json"
status() {  # merge key=value pairs (numbers or strings) into the status file the gateway reads
  python3 - "$STATUS" "$@" <<'PY'
import json, os, sys, tempfile
# Runs as root in a folder the app's user owns: never follow a link planted there (read or write).
path, pairs = sys.argv[1], sys.argv[2:]
try:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as f:
        cur = json.load(f)
    cur = cur if isinstance(cur, dict) else {}
except (OSError, ValueError):
    cur = {}
for p in pairs:
    k, _, v = p.partition("=")
    try:
        cur[k] = float(v) if v.replace(".", "", 1).isdigit() else (None if v == "" else v)
    except ValueError:
        cur[k] = v
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".backup_status.")  # O_EXCL: a fresh file
with os.fdopen(fd, "w") as f:
    json.dump(cur, f)
    os.fchmod(f.fileno(), 0o644)
    os.fchown(f.fileno(), 10001, 10001)
os.replace(tmp, path)   # rename replaces a link itself, never its target
PY
}
if [ "$LABEL" = mark ]; then
  case "${2:-}" in offsite_at|restore_drill_ok_at) status "$2=$(date +%s)"; exit 0;; esac
  echo "usage: backup.sh mark offsite_at|restore_drill_ok_at" >&2; exit 2
fi
case "$LABEL" in nightly|pre-deploy|manual) ;; *) echo "label must be nightly, pre-deploy or manual" >&2; exit 2;; esac
failed() { status "last_failed_at=$(date +%s)" "last_error=${1:-the backup script stopped with an error}"; }
trap 'failed' ERR
TS=$(date -u +%Y%m%d-%H%M%S)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
OUT="$ROOT/backups/$TS-$LABEL.tar.gpg"

# Every account's database (and the gateway's) as a consistent online copy, each integrity-checked. The shared
# listing catalog and per-user runtime caches are rebuildable. Mesa shader caches also use
# the .db suffix but are not SQLite. Keep the find and archive exclusions in sync.
mkdir -p "$TMP/db"
while IFS= read -r -d '' db; do
  rel=${db#"$ROOT/"}
  mkdir -p "$TMP/db/$(dirname "$rel")"
  sqlite3 "$db" ".backup '$TMP/db/$rel'"
  check=$(sqlite3 "$TMP/db/$rel" "pragma integrity_check")
  if [ "$check" != "ok" ]; then
    echo "$(date -u +%FT%TZ) backup refused: integrity check failed for $rel: $check" >&2
    failed "a database failed its integrity check"
    trap - ERR
    exit 1
  fi
done < <(find "$ROOT/data" -path "$ROOT/data/catalog" -prune -o -path "$ROOT/data/users/*/.cache" -type d -prune -o -name '*.db' -type f -print0)
# A running agent creates and removes its database journal (excluded) while this reads the folder; GNU tar then
# exits 1 ("file changed as we read it") with a valid archive. Databases are copied consistently above, so exit 1
# is accepted and only a fatal error (2) stops the backup (2026-12-18: this stopped a deploy).
tar -C "$ROOT" --warning=no-file-changed --exclude='*.db' --exclude='*.db-wal' --exclude='*.db-shm' \
    --exclude='*.db-journal' --exclude='data/logs' --exclude='data/users/*/.cache' --exclude='data/catalog' \
    --exclude='data/models' --exclude='*/agent.log*' \
    -czf "$TMP/files.tgz" data $( [ -f "$ROOT/config.yaml" ] && echo config.yaml ) || [ $? -eq 1 ]
( cd "$TMP" && { sha256sum files.tgz; find db -type f -print0 | xargs -0 -r sha256sum; } >SHA256SUMS )
tar -C "$TMP" -cf - . | gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-file "$ROOT/.backup_key" \
    --symmetric --cipher-algo AES256 -o "$OUT"
chmod 600 "$OUT"

prune() {  # keep the newest $2 backups with label $1
  { ls -1t "$ROOT/backups/"*-"$1".tar.gpg 2>/dev/null || true; } | tail -n +"$(( $2 + 1 ))" | xargs -r rm -f
}
prune nightly 14
prune pre-deploy 6
status "last_ok_at=$(date +%s)" "last_label=$LABEL" "size_mb=$(( $(stat -c %s "$OUT") / 1048576 ))" \
       "count=$(ls -1 "$ROOT"/backups/*.tar.gpg | wc -l)" "free_gb=$(df -BG --output=avail "$ROOT/backups" | tail -1 | tr -dc 0-9)"
echo "$OUT"

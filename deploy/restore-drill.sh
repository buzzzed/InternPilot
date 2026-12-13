#!/usr/bin/env bash
# Prove a backup can be restored, without touching the live data or the running site:
#   restore-drill.sh [BACKUP.tar.gpg]        (default: the newest backup)
# Decrypts into a private temporary folder, verifies checksums and every database's integrity, then runs the
# current app image against that copy with networking off (scripts/restore_check.py: schema versions, the accounts
# database, each account's folder, and that each account's encrypted secrets open with the server's key). The copy
# is deleted afterwards. On success the date is recorded for Admin -> Health.
set -euo pipefail
ROOT=/srv/internpilot
FILE="${1:-$(ls -1t "$ROOT"/backups/*.tar.gpg | head -1)}"
TAG=$(sed -n 's/^INTERNPILOT_TAG=//p' "$ROOT/.env")
WORK=$(mktemp -d "$ROOT/restore-drill.XXXXXX")
chmod 700 "$WORK"
trap 'rm -rf "$WORK"' EXIT
start=$(date +%s)

gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$ROOT/.backup_key" -d "$FILE" | tar -C "$WORK" -xf -
( cd "$WORK" && sha256sum -c --quiet SHA256SUMS )
mkdir -p "$WORK/x" && tar -C "$WORK/x" -xzf "$WORK/files.tgz"
[ -d "$WORK/db/data" ] && cp -a "$WORK/db/data/." "$WORK/x/data/"
chown -R 10001:10001 "$WORK/x"

# The image reads the key from the environment; it is passed through, never written into the copy.
set -a; . "$ROOT/.env"; set +a
result=$(docker run --rm --network none --memory 512m --security-opt no-new-privileges:true \
  -e INTERNPILOT_SECRET_KEY -v "$WORK/x/data:/restore/data" --entrypoint python \
  "internpilot:$TAG" scripts/restore_check.py /restore/data)
echo "$result"
secs=$(( $(date +%s) - start ))
echo "$result" | python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin)["ok"] else 1)'
"$ROOT/bin/backup.sh" mark restore_drill_ok_at
echo "restore drill passed in ${secs}s using $(basename "$FILE")"

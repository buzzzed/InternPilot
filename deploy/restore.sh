#!/usr/bin/env bash
# Put a backup back: restore.sh /srv/internpilot/backups/<file>.tar.gpg
# Stops the app, keeps the current data as data.before-restore-<time>, restores, checks, starts the app again.
set -euo pipefail
ROOT=/srv/internpilot
FILE="${1:?usage: restore.sh BACKUP.tar.gpg}"
TS=$(date -u +%Y%m%d-%H%M%S)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$ROOT/.backup_key" -d "$FILE" | tar -C "$TMP" -xf -
( cd "$TMP" && sha256sum -c --quiet SHA256SUMS )
for db in "$TMP/internpilot.db" $(find "$TMP/db" -name '*.db' -type f 2>/dev/null); do
  [ -f "$db" ] || continue
  [ "$(sqlite3 "$db" 'pragma integrity_check')" = ok ] || { echo "backup database is damaged: ${db#"$TMP/"}" >&2; exit 1; }
done

cd "$ROOT"
docker compose stop app >/dev/null 2>&1 || true
mv data "data.before-restore-$TS"
mkdir -p "$TMP/x" && tar -C "$TMP/x" -xzf "$TMP/files.tgz"
mv "$TMP/x/data" data
[ -f "$TMP/x/config.yaml" ] && cp "$TMP/x/config.yaml" config.yaml
[ -f "$TMP/internpilot.db" ] && cp "$TMP/internpilot.db" data/internpilot.db   # backups from before the beta
[ -d "$TMP/db/data" ] && cp -a "$TMP/db/data/." data/
for keep in models catalog; do   # left out of backups: rebuilt or re-downloaded, but no need to
  [ -d "data.before-restore-$TS/$keep" ] && [ ! -e "data/$keep" ] && cp -a "data.before-restore-$TS/$keep" "data/$keep"
done
chown -R 10001:10001 data && chmod 700 data
docker compose up -d app >/dev/null
echo "Restored $FILE (previous data kept in $ROOT/data.before-restore-$TS)."

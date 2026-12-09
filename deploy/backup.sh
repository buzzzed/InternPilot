#!/usr/bin/env bash
# Encrypted backup of everything InternPilot keeps: the database (a consistent online copy, integrity-checked),
# profile, resume, receipts, logos, encrypted secrets and config.yaml.
#   backup.sh nightly|pre-deploy|manual   -> /srv/internpilot/backups/<UTC time>-<label>.tar.gpg
# Encrypted with AES-256 (gpg, symmetric) using /srv/internpilot/.backup_key, which is never inside a backup.
# Keeps the newest 14 nightly and 6 pre-deploy backups; manual ones are kept until removed.
set -euo pipefail
ROOT=/srv/internpilot
LABEL="${1:-manual}"
case "$LABEL" in nightly|pre-deploy|manual) ;; *) echo "label must be nightly, pre-deploy or manual" >&2; exit 2;; esac
TS=$(date -u +%Y%m%d-%H%M%S)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
OUT="$ROOT/backups/$TS-$LABEL.tar.gpg"

if [ -f "$ROOT/data/internpilot.db" ]; then
  sqlite3 "$ROOT/data/internpilot.db" ".backup '$TMP/internpilot.db'"
  check=$(sqlite3 "$TMP/internpilot.db" "pragma integrity_check")
  if [ "$check" != "ok" ]; then
    echo "$(date -u +%FT%TZ) backup refused: database integrity check failed: $check" >&2
    exit 1
  fi
fi
tar -C "$ROOT" --exclude='data/internpilot.db' --exclude='data/internpilot.db-*' --exclude='data/logs' \
    -czf "$TMP/files.tgz" data $( [ -f "$ROOT/config.yaml" ] && echo config.yaml )
( cd "$TMP" && sha256sum files.tgz $( [ -f internpilot.db ] && echo internpilot.db ) >SHA256SUMS )
tar -C "$TMP" -cf - . | gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-file "$ROOT/.backup_key" \
    --symmetric --cipher-algo AES256 -o "$OUT"
chmod 600 "$OUT"

prune() {  # keep the newest $2 backups with label $1
  { ls -1t "$ROOT/backups/"*-"$1".tar.gpg 2>/dev/null || true; } | tail -n +"$(( $2 + 1 ))" | xargs -r rm -f
}
prune nightly 14
prune pre-deploy 6
echo "$OUT"

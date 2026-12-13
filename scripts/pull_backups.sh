#!/usr/bin/env bash
# Keep a copy of the newest encrypted backups off the server, on this Mac (run it weekly, or from launchd).
#   scripts/pull_backups.sh [root@SERVER] [DEST]      default DEST: ~/InternPilot-backups
# Copies the newest nightly and pre-deploy backups (still encrypted; they are useless without the backup key), keeps
# the newest 8 here, and tells the server so Admin -> Health can show when a copy last left it.
# The backup key is NOT copied by this script: save /srv/internpilot/.backup_key once in your password manager, or
# losing the server loses the ability to decrypt these copies.
set -euo pipefail
SERVER="${1:-root@155.138.212.9}"
DEST="${2:-$HOME/InternPilot-backups}"
mkdir -p "$DEST" && chmod 700 "$DEST"
files=$(ssh -o BatchMode=yes "$SERVER" 'ls -1t /srv/internpilot/backups/*-nightly.tar.gpg | head -1; ls -1t /srv/internpilot/backups/*-pre-deploy.tar.gpg 2>/dev/null | head -1')
for f in $files; do
  name=$(basename "$f")
  if [ ! -f "$DEST/$name" ]; then
    scp -q -o BatchMode=yes "$SERVER:$f" "$DEST/$name.part" && mv "$DEST/$name.part" "$DEST/$name"
    remote=$(ssh -o BatchMode=yes "$SERVER" "sha256sum '$f'" | cut -d' ' -f1)
    local_sum=$(shasum -a 256 "$DEST/$name" | cut -d' ' -f1)
    [ "$remote" = "$local_sum" ] || { echo "checksum mismatch for $name" >&2; rm -f "$DEST/$name"; exit 1; }
    echo "copied $name"
  fi
done
chmod 600 "$DEST"/*.tar.gpg
ls -1t "$DEST"/*.tar.gpg | tail -n +9 | while read -r old; do rm -f "$old"; done
ssh -o BatchMode=yes "$SERVER" /srv/internpilot/bin/backup.sh mark offsite_at
echo "off-server copies in $DEST: $(ls -1 "$DEST"/*.tar.gpg | wc -l | tr -d ' ')"

#!/usr/bin/env bash
# Pull the latest code and reinstall in place. Your data/, config.yaml, profile, history and Keychain entries
# are untouched; database migrations run when the service starts.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "You have local changes to tracked files; commit or stash them first." >&2
  exit 1
fi
git pull --ff-only
exec scripts/install.sh "$@"

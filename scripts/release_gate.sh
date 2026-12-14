#!/usr/bin/env bash
# The release gate while GitHub Actions can't run (billing): CI's checks on a clean export of one commit, so
# uncommitted work in this checkout can't make a release look green.
#   scripts/release_gate.sh [COMMIT]          default HEAD; writes docs/benchmarks/release-gate-<sha>.txt
# Needs this checkout's .venv (Python deps) and network-free local tools only. Takes ~25 minutes (full suite).
# `test_assist_mode_clicks_submit_itself` needs a display and is deselected here, as documented in AGENTS.md.
set -uo pipefail
HERE=$(cd "$(dirname "$0")/.." && pwd)
SHA=$(git -C "$HERE" rev-parse --short=12 "${1:-HEAD}")
WORK=$(mktemp -d "${TMPDIR:-/tmp}/gate-$SHA.XXXX")
OUT="$HERE/docs/benchmarks/release-gate-$SHA.txt"
PY="$HERE/.venv/bin/python"
git -C "$HERE" archive "$SHA" | tar -x -C "$WORK"
cd "$WORK"
ln -s "$HERE/.venv" .venv
fail=0
step() {
  local name=$1; shift
  local t=$SECONDS
  if "$@" >"$WORK/$name.log" 2>&1; then r=PASS; else r=FAIL; fail=1; fi
  printf '%-10s %s  %ss  %s\n' "$name" "$r" "$((SECONDS - t))" "$(tail -1 "$WORK/$name.log" | cut -c1-120)" | tee -a "$OUT.tmp"
}
: >"$OUT.tmp"
echo "release gate for $SHA ($(date -u +%FT%TZ))" | tee -a "$OUT.tmp"
step records "$PY" scripts/check_records.py
step ruff "$HERE/.venv/bin/ruff" check .
step mypy "$HERE/.venv/bin/mypy"
step backend "$PY" -m pytest -q -p no:cacheprovider -x --timeout 900 \
     --deselect tests/test_portals.py::test_assist_mode_clicks_submit_itself
if [ -d "$HERE/web/node_modules" ]; then
  ln -s "$HERE/web/node_modules" web/node_modules
  step web bash -c 'cd web && npm run -s typecheck && npx vitest run && npm run -s build'
fi
if [ -d "$HERE/extension/node_modules" ]; then
  ln -s "$HERE/extension/node_modules" extension/node_modules
  step extension bash -c 'cd extension && npm test'
fi
mv "$OUT.tmp" "$OUT"
echo "logs in $WORK; summary in $OUT"
exit $fail

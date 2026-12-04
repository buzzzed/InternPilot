#!/usr/bin/env bash
# One command for the whole system: sets up what is missing, then starts the agent and the dashboard.
#
#   ./run.sh                    agent + dashboard (dry run unless config.yaml says otherwise)
#   ./run.sh status | pause | resume | stop | doctor | demo | ...   any `python -m internpilot` command
#
# First run: creates .venv, installs Python packages and Chromium, copies config.example.yaml to config.yaml,
# and builds the dashboard (needs Node.js 20+; without it the agent runs and the dashboard shows build steps).
set -euo pipefail
cd "$(dirname "$0")"

PY=${PYTHON:-python3}
if [ ! -x .venv/bin/python ]; then
  echo "Creating .venv"
  "$PY" -m venv .venv
fi
stamp=.venv/.requirements.sha
want=$(shasum requirements.txt | cut -d' ' -f1)
if [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$want" ]; then
  echo "Installing Python packages"
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt
  .venv/bin/python -m playwright install chromium
  echo "$want" > "$stamp"
fi
if [ ! -f config.yaml ]; then
  cp config.example.yaml config.yaml
  echo "Created config.yaml from the example (dry run: nothing is submitted)."
fi
mkdir -p data
if [ ! -f data/profile.yaml ]; then
  echo "No data/profile.yaml yet. Copy profiles/example_profile.yaml to data/profile.yaml and fill it in,"
  echo "or try the synthetic demo first: ./run.sh demo"
  [ "${1:-start}" = "demo" ] || [ "${1:-start}" = "doctor" ] || exit 2
fi
exec .venv/bin/python -m internpilot "${@:-start}"

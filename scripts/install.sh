#!/usr/bin/env bash
# Install (or update in place) InternPilot as a background service on macOS, plus the Chrome extension's helper.
#
#   scripts/install.sh            install / reinstall; keeps your data, config, profile and history
#   scripts/install.sh --no-start register everything but do not start the service now
#
# What it does:
#   1. Python virtualenv, packages and Playwright's Chromium
#   2. config.yaml from the example if you have none (dry run: nothing is submitted)
#   3. moves ANTHROPIC_API_KEY from this shell into the macOS Keychain (launchd services never read ~/.zshrc)
#   4. builds the dashboard (web/) and the Chrome extension (extension/dist)
#   5. registers the Chrome native messaging host (lets only the InternPilot extension get the local token)
#   6. registers a launchd LaunchAgent: starts at login, restarts after a crash, never runs twice
#   7. health checks
#
# Nothing personal is copied anywhere: data/ stays where it is, and the service runs from this folder.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)
LABEL=com.internpilot.agent
HOST=com.internpilot.host
EXT_ID=amjjnamlgpmgmliiafjojgdlaobcagdo
SUPPORT="$HOME/Library/Application Support/InternPilot"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
START=1
[ "${1:-}" = "--no-start" ] && START=0

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { printf '\n\033[31m%s\033[0m\n' "$*" >&2; exit 1; }

[ "$(uname)" = "Darwin" ] || die "The background service uses launchd (macOS). On Linux use ./run.sh or Docker."

say "1/7  Python environment"
PY=${PYTHON:-python3}
command -v "$PY" >/dev/null || die "python3 not found (3.11+ needed)."
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || die "Python 3.11+ needed."
[ -x .venv/bin/python ] || "$PY" -m venv .venv
stamp=.venv/.requirements.sha
want=$(shasum requirements.txt | cut -d' ' -f1)
if [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$want" ]; then
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt
  echo "$want" > "$stamp"
fi
.venv/bin/python -m playwright install chromium >/dev/null
echo "ok"

say "2/7  Configuration and data"
if [ ! -f config.yaml ]; then
  cp config.example.yaml config.yaml
  echo "Created config.yaml (dry run: nothing is submitted)."
fi
mkdir -p data/logs
chmod 700 data
if [ ! -f data/profile.yaml ]; then
  die "No data/profile.yaml. Copy profiles/example_profile.yaml to data/profile.yaml, fill it in, then run this again."
fi
echo "Keeping your existing data in $ROOT/data"

say "3/7  API key"
if [ -n "${ANTHROPIC_API_KEY:-}" ]; then
  .venv/bin/python -m internpilot set-api-key --from-env
else
  src=$(.venv/bin/python -c 'from internpilot.secrets import key_source; print(key_source())')
  if [ "$src" = "keychain" ]; then
    echo "Using the key already in your Keychain."
  else
    echo "No Anthropic API key found. InternPilot still works with its deterministic rules; to add one later:"
    echo "  .venv/bin/python -m internpilot set-api-key"
  fi
fi

say "4/7  Dashboard and Chrome extension"
command -v npm >/dev/null || die "Node.js 20+ is needed to build the dashboard and the extension (brew install node)."
(cd web && npm ci --no-audit --no-fund --silent && npm run build --silent >/dev/null)
(cd extension && npm ci --no-audit --no-fund --silent && npm run build --silent)

say "5/7  Chrome native messaging host"
mkdir -p "$SUPPORT"
cat > "$SUPPORT/native-host" <<EOF
#!/bin/sh
# Started by Chrome for the InternPilot extension only (see allowed_origins in $HOST.json).
cd "$ROOT" && exec "$ROOT/.venv/bin/python" -m internpilot.native_host
EOF
chmod 755 "$SUPPORT/native-host"
for browser in "Google/Chrome" "Google/Chrome Beta" "Chromium"; do
  dir="$HOME/Library/Application Support/$browser"
  [ -d "$dir" ] || continue
  mkdir -p "$dir/NativeMessagingHosts"
  cat > "$dir/NativeMessagingHosts/$HOST.json" <<EOF
{
  "name": "$HOST",
  "description": "InternPilot local connection",
  "path": "$SUPPORT/native-host",
  "type": "stdio",
  "allowed_origins": ["chrome-extension://$EXT_ID/"]
}
EOF
  echo "Registered for $browser"
done

say "6/7  Background service (launchd)"
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$ROOT/.venv/bin/python</string><string>-m</string><string>internpilot</string>
    <string>start</string><string>--skip-build</string><string>--wait-for-lock</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>RunAtLoad</key><true/>
  <!-- Restart after a crash; a clean exit (internpilot shutdown) stays down until the next login. -->
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>ExitTimeOut</key><integer>60</integer>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONUNBUFFERED</key><string>1</string>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin</string>
  </dict>
  <key>StandardOutPath</key><string>$ROOT/data/logs/service.log</string>
  <key>StandardErrorPath</key><string>$ROOT/data/logs/service.log</string>
</dict>
</plist>
EOF
plutil -lint "$PLIST" >/dev/null
DOMAIN="gui/$(id -u)"
if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  # bootout returns before the old process has finished winding down
  for _ in $(seq 1 60); do launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break; sleep 1; done
fi
if [ "$START" = 1 ]; then
  launchctl bootstrap "$DOMAIN" "$PLIST"
  echo "Registered and started $LABEL"
else
  echo "Registered $LABEL (starts at next login, or: launchctl bootstrap $DOMAIN $PLIST)"
fi

say "7/7  Health checks"
.venv/bin/python -m internpilot doctor || true
if [ "$START" = 1 ]; then
  port=$(.venv/bin/python -c 'from internpilot.config import load_settings; print(load_settings("config.yaml").dashboard_port)')
  for _ in $(seq 1 45); do
    curl -fsS "http://127.0.0.1:$port/api/health" >/dev/null 2>&1 && break
    sleep 1
  done
  if curl -fsS "http://127.0.0.1:$port/api/health" >/dev/null 2>&1; then
    echo "Backend answering on http://127.0.0.1:$port"
  else
    die "The service did not come up. See $ROOT/data/logs/service.log"
  fi
fi

cat <<EOF

Done.

Load the Chrome extension (once):
  1. Open chrome://extensions
  2. Turn on Developer mode (top right)
  3. Click "Load unpacked" and choose: $ROOT/extension/dist
  4. Pin InternPilot from the puzzle-piece menu

Dashboard: http://127.0.0.1:8765
Update:    scripts/update.sh        Uninstall: scripts/uninstall.sh
EOF

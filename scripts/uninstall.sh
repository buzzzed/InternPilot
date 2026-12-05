#!/usr/bin/env bash
# Remove the background service and the Chrome helper. Your data/ folder (profile, history, database) is kept;
# delete it yourself if you want it gone. Remove the extension from chrome://extensions.
#
#   scripts/uninstall.sh              stop and unregister
#   scripts/uninstall.sh --forget-key also delete the API key from the Keychain
set -euo pipefail
cd "$(dirname "$0")/.."
LABEL=com.internpilot.agent
HOST=com.internpilot.host
DOMAIN="gui/$(id -u)"
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null && echo "Stopped $LABEL" || echo "$LABEL was not running"
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
for browser in "Google/Chrome" "Google/Chrome Beta" "Chromium"; do
  rm -f "$HOME/Library/Application Support/$browser/NativeMessagingHosts/$HOST.json"
done
rm -rf "$HOME/Library/Application Support/InternPilot"
if [ "${1:-}" = "--forget-key" ]; then
  security delete-generic-password -s InternPilot -a anthropic_api_key >/dev/null 2>&1 \
    && echo "Deleted the API key from the Keychain" || echo "No API key in the Keychain"
fi
echo "Uninstalled. Your data is still in $(pwd)/data. Remove the extension from chrome://extensions."

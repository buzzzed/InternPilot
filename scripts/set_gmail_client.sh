#!/usr/bin/env bash
# Turn on "Connect Gmail" for every account on the server: stores InternPilot's own Google OAuth client there.
#   scripts/set_gmail_client.sh [root@SERVER]
# You paste the client ID and secret here; the secret isn't shown, saved on this Mac or put on a command line. Both are
# checked with Google before anything on the server changes. Restarts the app (about a minute).
set -euo pipefail
SERVER="${1:-root@155.138.212.9}"
SITE="$(ssh -n -o ConnectTimeout=15 "$SERVER" "sed -n 's/^INTERNPILOT_PUBLIC_URL=//p' /srv/internpilot/.env" | tr -d "\"' " | sed 's:/*$::')"
[[ "$SITE" == https://* ]] || { echo "The server has no public address set."; exit 1; }
BACK="$SITE/api/mail/gmail/callback"
echo "In Google Cloud > Clients, create a 'Web application' client with this Authorized redirect URI:"
echo "  $BACK"
echo
read -r -p "Client ID: " ID
read -r -s -p "Client secret (hidden): " SECRET; echo
ID="$(printf %s "$ID" | tr -d '[:space:]')"; SECRET="$(printf %s "$SECRET" | tr -d '[:space:]')"
[[ "$ID" =~ ^[0-9]{6,20}-[0-9a-z]{10,64}\.apps\.googleusercontent\.com$ ]] || { echo "That isn't a Google client ID (it ends in .apps.googleusercontent.com). Nothing changed."; exit 1; }
[[ "$SECRET" =~ ^[A-Za-z0-9_-]{8,200}$ ]] || { echo "That doesn't look like a client secret (it usually starts with GOCSPX-). Nothing changed."; exit 1; }

where="$(curl -sS -m 20 -o /dev/null -w '%{redirect_url}' -G https://accounts.google.com/o/oauth2/v2/auth \
  --data-urlencode "client_id=$ID" --data-urlencode "redirect_uri=$BACK" --data-urlencode response_type=code \
  --data-urlencode "scope=openid email" --data-urlencode state=check)"
if [[ -z "$where" || "$where" == *"/oauth/error"* ]]; then
  echo "Google doesn't accept this client with that redirect URI yet. Check that it matches exactly:"
  echo "  $BACK"
  echo "New clients can take a few minutes to start working. Nothing changed."; exit 1
fi
# A made-up code: Google answers invalid_grant when the ID and secret belong together, invalid_client when they don't.
answer="$(printf 'grant_type=authorization_code&code=check&client_id=%s&client_secret=%s&redirect_uri=%s' "$ID" "$SECRET" "$BACK" |
  curl -sS -m 20 --data @- https://oauth2.googleapis.com/token)"
[[ "$answer" == *invalid_grant* ]] || { echo "Google says the ID and secret don't belong together. Nothing changed."; exit 1; }
echo "Google accepts the client. Saving it on the server and restarting InternPilot..."

printf '%s\n%s\n' "$ID" "$SECRET" | ssh -o ConnectTimeout=15 "$SERVER" 'set -eu
  umask 077; IFS= read -r id; IFS= read -r secret; cd /srv/internpilot
  tmp=$(mktemp .env.XXXXXX)
  grep -vE "^INTERNPILOT_GMAIL_CLIENT_(ID|SECRET)=" .env > "$tmp"
  [ -z "$(tail -c1 "$tmp")" ] || echo >> "$tmp"
  printf "INTERNPILOT_GMAIL_CLIENT_ID=%s\nINTERNPILOT_GMAIL_CLIENT_SECRET=%s\n" "$id" "$secret" >> "$tmp"
  chmod 600 "$tmp"; cp -p .env .env.before-gmail; mv "$tmp" .env
  docker compose up -d app 2>&1 | tail -1
  for i in $(seq 1 48); do
    [ "$(docker inspect -f "{{.State.Health.Status}}" internpilot-app-1 2>/dev/null)" = healthy ] && { rm -f .env.before-gmail; echo healthy; exit 0; }
    sleep 5
  done
  echo "The app did not come back healthy; restoring the previous settings."; mv .env.before-gmail .env; docker compose up -d app; exit 1'
echo "Done. Everyone can now use Settings > Email > Connect Gmail: $SITE/settings/email"

#!/usr/bin/env bash
# Ship a new InternPilot version to this server without risking its data. Run as root (CI: via deploy-ssh).
#
#   deploy.sh build SHA     < source.tar.gz     build the image here from a `git archive` of commit SHA
#   deploy.sh load SHA      < image.tar.gz      load an image CI built (`docker save internpilot:SHA | gzip`)
#   deploy.sh release SHA                       switch to internpilot:SHA (below)
#   deploy.sh rollback                          switch back to the previous version
#   deploy.sh status
#
# release: encrypted pre-deploy backup -> start the new version (its migrations run at startup) -> wait until the
# app reports healthy and the site answers over HTTPS. If it doesn't within 4 minutes, the previous version comes
# back, and if the database schema changed it is restored from that backup first. A failed deploy never leaves
# the site down or the data half-migrated.
set -euo pipefail
ROOT=/srv/internpilot
cd "$ROOT"
LOG="$ROOT/deploys.log"
say() { echo "$(date -u +%FT%TZ) $*" | tee -a "$LOG" >&2; }
valid_sha() { [[ "$1" =~ ^[0-9a-f]{7,40}$ ]] || { echo "not a commit id: $1" >&2; exit 2; }; }
current_tag() { sed -n 's/^INTERNPILOT_TAG=//p' .env; }
set_tag() { sed -i "s/^INTERNPILOT_TAG=.*/INTERNPILOT_TAG=$1/" .env; }
schema() {  # every account's database schema (before the beta: the one data/internpilot.db)
  local out="" db
  for db in data/internpilot.db data/users/*/internpilot.db; do
    [ -f "$db" ] && out+="$(sqlite3 "$db" "select version_num from alembic_version" 2>/dev/null || echo '?') "
  done
  echo "${out:-none}"
}
layout() { [ -d data/users ] && echo beta || echo single; }
domain() { sed -n 's/^INTERNPILOT_DOMAIN=//p' .env; }

sync_files() {  # compose.yml, Caddyfile and these scripts come from the image being released
  local tag=$1 tmp
  tmp=$(mktemp -d)
  docker run --rm --entrypoint sh "internpilot:$tag" -c 'cd /app/deploy && tar -cf - .' | tar -C "$tmp" -xf -
  install -m 644 "$tmp/compose.yml" "$ROOT/compose.yml"
  install -m 644 "$tmp/Caddyfile" "$ROOT/Caddyfile"
  for f in deploy.sh deploy-ssh backup.sh restore.sh restore-drill.sh; do
    if [ -f "$tmp/$f" ]; then install -m 755 "$tmp/$f" "$ROOT/bin/$f.new"; fi
  done
  for f in deploy.sh deploy-ssh backup.sh restore.sh restore-drill.sh; do
    if [ -f "$ROOT/bin/$f.new" ]; then mv "$ROOT/bin/$f.new" "$ROOT/bin/$f"; fi
  done
  rm -rf "$tmp"
}

healthy() {  # the container's own health check, then the public site over HTTPS
  local deadline=$((SECONDS + 240)) state
  while (( SECONDS < deadline )); do
    state=$(docker inspect -f '{{.State.Health.Status}}' internpilot-app-1 2>/dev/null || echo missing)
    if [ "$state" = healthy ] && curl -fsS --max-time 8 "https://$(domain)/api/health" >/dev/null 2>&1; then
      return 0
    fi
    [ "$state" = unhealthy ] && return 1
    sleep 5
  done
  return 1
}

release() {
  local new=$1 prev before backup
  docker image inspect "internpilot:$new" >/dev/null 2>&1 || { say "no image internpilot:$new; build or load it first"; exit 1; }
  [ -f config.yaml ] || { say "no $ROOT/config.yaml yet: migrate the data first (scripts/cloud_migrate.py)"; exit 1; }
  prev=$(current_tag)
  before="$(schema)$(layout)"
  backup=$("$ROOT/bin/backup.sh" pre-deploy)
  say "release $new (from $prev, schema $before); backup $backup"
  sync_files "$new"
  set_tag "$new"
  docker compose up -d --remove-orphans
  if healthy; then
    say "release $new healthy (schema $(schema))"
    echo "$prev" >"$ROOT/.previous_tag"
    # keep this version, the previous one and one more for rollback; drop older images
    docker images --format '{{.Tag}}' internpilot | grep -vxF -e "$new" -e "$prev" -e none | tail -n +2 |
      xargs -r -I{} docker rmi "internpilot:{}" >/dev/null 2>&1 || true
    return 0
  fi
  say "release $new FAILED health checks; rolling back to $prev"
  docker compose logs --tail 80 app >>"$LOG" 2>&1 || true
  docker compose stop app
  if [ "$(schema)$(layout)" != "$before" ]; then
    say "data changed ($before -> $(schema)$(layout)): restoring the data from $backup"
    "$ROOT/bin/restore.sh" "$backup" >>"$LOG" 2>&1
    docker compose stop app
  fi
  if [ "$prev" != none ] && docker image inspect "internpilot:$prev" >/dev/null 2>&1; then
    sync_files "$prev"
    set_tag "$prev"
    docker compose up -d --remove-orphans
    healthy && say "rolled back to $prev" || say "previous version $prev is not healthy either: check $LOG"
  fi
  exit 1
}

cmd="${1:-status}"
case "$cmd" in
  build)
    sha=${2:?SHA}; valid_sha "$sha"
    rm -rf "$ROOT/src/$sha" && mkdir -p "$ROOT/src/$sha"
    tar -C "$ROOT/src/$sha" -xzf -
    say "building internpilot:$sha"
    docker build -q -t "internpilot:$sha" "$ROOT/src/$sha" >/dev/null
    { ls -1dt "$ROOT"/src/*/ 2>/dev/null || true; } | tail -n +3 | xargs -r rm -rf
    say "built internpilot:$sha" ;;
  load)
    sha=${2:?SHA}; valid_sha "$sha"
    gunzip | docker load -q >/dev/null
    docker image inspect "internpilot:$sha" >/dev/null || { say "the loaded image is not internpilot:$sha"; exit 1; }
    say "loaded internpilot:$sha" ;;
  release)
    sha=${2:?SHA}; valid_sha "$sha"; release "$sha" ;;
  rollback)
    prev=$(cat "$ROOT/.previous_tag" 2>/dev/null || echo none)
    [ "$prev" != none ] || { echo "no previous version recorded" >&2; exit 1; }
    release "$prev" ;;
  status)
    echo "version: $(current_tag)  previous: $(cat "$ROOT/.previous_tag" 2>/dev/null || echo none)  schema: $(schema)"
    docker compose ps --format 'table {{.Service}}\t{{.Status}}' ;;
  *) echo "usage: deploy.sh build|load|release SHA, rollback, status" >&2; exit 2 ;;
esac

#!/usr/bin/env bash
# Deploy one preview stack on mbp. Usage: preview_deploy.sh <name> <port>
#   <name>  pr-<n> or main
#   <port>  host API port (main: 8300, PR n: 8310 + n % 90)
#
# Run from the repo checkout (needs .git for the version). The checkout is
# rsynced to ~/dev/previews/<name>/ and compose runs from there, never from
# the shared runner workspace.
#
# First admin is created via POST /api/v1/auth/setup:
#   username dev / password dev-preview-pw / email dev@lkstrp.de
# (the server enforces only a minimum length of 8).
#
# PR stacks are ephemeral (down -v before every deploy). main keeps its DB
# volume and ~/dev/previews/main/data (rsync excludes /data).
set -euo pipefail
export PATH="/opt/homebrew/bin:$HOME/.local/bin:$PATH"
# Serial builds. All four backend services share one image, and parallel
# builds export the same 2GB layers four times and blow the colima disk.
export COMPOSE_PARALLEL_LIMIT=1

NAME=${1:?usage: preview_deploy.sh <name> <port>}
PORT=${2:?usage: preview_deploy.sh <name> <port>}
[[ "$NAME" == main || "$NAME" =~ ^pr-[0-9]+$ ]] || { echo "bad name: $NAME (want main or pr-<n>)" >&2; exit 1; }

DEST="$HOME/dev/previews/$NAME"
PROJECT="pypsa-$NAME"
# compose.test.yaml adds the fixture-workflow gitserver the seeded run clones
# from. compose.preview.yaml stays last so its resets win.
COMPOSE=(docker compose -p "$PROJECT" -f compose/compose.yaml -f compose/compose.test.yaml -f compose/compose.preview.yaml --env-file compose/.env.local)

# Cap: at most 3 concurrent PR stacks (a redeploy of self does not count).
if [[ "$NAME" == pr-* ]]; then
  count=$(docker compose ls -a --format json | PROJECT="$PROJECT" python3 -c "
import json, os, sys
print(sum(1 for p in json.load(sys.stdin)
          if p[\"Name\"].startswith(\"pypsa-pr-\") and p[\"Name\"] != os.environ[\"PROJECT\"]))")
  if (( count >= 3 )); then
    echo "preview cap reached: $count other pypsa-pr-* stacks up" >&2
    exit 1
  fi
fi

# Version from this git checkout; the rsynced copy has no .git.
PYPSA_APP_VERSION=$(uv run --quiet --with setuptools-scm --no-project python -c "from setuptools_scm import get_version; print(get_version())")
export PYPSA_APP_VERSION APP_PORT="$PORT" PREVIEW_NAME="$NAME"

# The n % 90 port formula collides for PRs 90 apart. Fail with a name instead
# of an opaque bind error from `up`.
other=$(grep -ls ":$PORT\$" "$HOME"/dev/previews/caddy/*.caddy 2>/dev/null | grep -v "/$NAME.caddy" || true)
[[ -z "$other" ]] || { echo "port $PORT already used by $(basename "$other" .caddy)" >&2; exit 1; }

mkdir -p "$DEST" "$HOME/dev/previews/caddy"
rsync -a --delete --exclude=.git --exclude=/data --exclude=frontend/app/node_modules ./ "$DEST/"

cd "$DEST"
# npm ci when the lockfile changed since the last install (npm stamps a copy).
( cd frontend/app && { cmp -s package-lock.json node_modules/.package-lock.json || npm ci; } && npx vite build )

if [[ "$NAME" == pr-* ]]; then
  # A failed down must fail the deploy, or the old volume survives and the
  # fresh-DB guarantee silently breaks (setup's 409 would mask it).
  "${COMPOSE[@]}" down -v --remove-orphans
  # The bind-mounted data/ tree is not a named volume; clear it too.
  rm -rf "$DEST/data"
fi
# The gitserver bind-mounts data/fixture-repo; build it before up.
./scripts/build_fixture_repo.sh >/dev/null
# build_fixture_repo rm -rf's the dir, so its inode changes every run. compose
# won't recreate the unchanged gitserver, leaving it bound to the old (now empty)
# inode under colima -> 404 healthcheck. Recreate it so it re-binds the new one.
"${COMPOSE[@]}" up -d --force-recreate --no-deps gitserver
"${COMPOSE[@]}" up -d --build --wait

# Idempotent first-admin bootstrap: 201 first run, 409 afterwards.
code=$(curl -s -o /dev/null --max-time 30 -w "%{http_code}" -X POST "http://127.0.0.1:$PORT/api/v1/auth/setup" -H "Content-Type: application/json" -d "{\"username\":\"dev\",\"email\":\"dev@lkstrp.de\",\"password\":\"dev-preview-pw\"}" || echo 000)
case "$code" in 201|409) ;; *) echo "auth/setup returned $code" >&2; exit 1 ;; esac

# Seed the e2e data surface (network, project, one fixture run).
./scripts/preview_seed.sh "$PORT"

printf "pypsa-app-%s.home.lkstrp.de:8080 {\n\treverse_proxy 127.0.0.1:%s\n}\n" "$NAME" "$PORT" > "$HOME/dev/previews/caddy/$NAME.caddy"
caddy reload --config /opt/homebrew/etc/Caddyfile

docker image prune -f >/dev/null
echo "deployed https://pypsa-app-$NAME.home.lkstrp.de (API :$PORT, project $PROJECT)"

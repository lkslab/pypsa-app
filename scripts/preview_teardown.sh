#!/usr/bin/env bash
# Tear down one preview stack. Usage: preview_teardown.sh <name>
# PR stacks lose their volumes and directory; main keeps both so its data
# survives (only its containers and caddy route go away).
set -euo pipefail
export PATH="/opt/homebrew/bin:$PATH"

NAME=${1:?usage: preview_teardown.sh <name>}
[[ "$NAME" == main || "$NAME" =~ ^pr-[0-9]+$ ]] || { echo "bad name: $NAME" >&2; exit 1; }
PROJECT="pypsa-$NAME"

if [[ "$NAME" == main ]]; then
  docker compose -p "$PROJECT" down --remove-orphans || true
else
  docker compose -p "$PROJECT" down -v --remove-orphans || true
  rm -rf "$HOME/dev/previews/$NAME"
fi
rm -f "$HOME/dev/previews/caddy/$NAME.caddy"
caddy reload --config /opt/homebrew/etc/Caddyfile
echo "torn down $PROJECT"

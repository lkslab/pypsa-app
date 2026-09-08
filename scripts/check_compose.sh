#!/usr/bin/env bash
# Validates every compose stack shape the repo ships, without starting any of
# them: `docker compose ... config --quiet` only renders, so this is safe to
# run against a host that already has a stack up. Four shapes:
#   dev       compose.yaml + .env.local
#   test      + compose.test.yaml
#   isolated  + compose.headless.yaml
#   preview   + compose.preview.yaml + compose.dev.yaml + the rendered
#             compose.preview-labels.yaml.tmpl (substituting its two known
#             variables with sed proves the template is valid YAML after
#             substitution; `config` proves the `!override`/`!reset` merges
#             resolve, which pre-commit's check-yaml hook cannot). Plain sed,
#             not envsubst: envsubst ships in gettext, which is not guaranteed
#             on a dev machine (e.g. stock macOS), and this job stays
#             dependency-free like the rest of the script.
# Run via `make check-compose`. Not part of `make check`, which stays Docker-free.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
compose_dir="$repo_root/compose"
preview_name=pr-0
preview_host=pr-0.dev.pypsa.org

check() {  # check <label> <compose-args...>
  local label=$1
  shift
  if docker compose "$@" config --quiet; then
    echo "OK: $label"
  else
    echo "FAILED: $label" >&2
    exit 1
  fi
}

check dev \
  -f "$compose_dir/compose.yaml" --env-file "$compose_dir/.env.local"

check test \
  -f "$compose_dir/compose.yaml" -f "$compose_dir/compose.test.yaml" \
  --env-file "$compose_dir/.env.local"

check isolated \
  -f "$compose_dir/compose.yaml" -f "$compose_dir/compose.test.yaml" \
  -f "$compose_dir/compose.headless.yaml" --env-file "$compose_dir/.env.local"

# Distinct project name so this never collides with a running dev/test stack.
labels_file=$(mktemp)
trap 'rm -f "$labels_file"' EXIT
sed -e "s/\${PREVIEW_NAME}/$preview_name/g" -e "s/\${PREVIEW_HOST}/$preview_host/g" \
  "$compose_dir/compose.preview-labels.yaml.tmpl" >"$labels_file"

PYPSA_APP_IMAGE=ghcr.io/lkslab/pypsa-app:check \
PREVIEW_HOST=$preview_host \
PREVIEW_NAME=$preview_name \
  check preview \
  -p "pypsa-$preview_name" \
  -f "$compose_dir/compose.yaml" -f "$compose_dir/compose.test.yaml" \
  -f "$compose_dir/compose.preview.yaml" -f "$compose_dir/compose.dev.yaml" \
  -f "$labels_file" --env-file "$compose_dir/.env.local"

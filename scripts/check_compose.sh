#!/usr/bin/env bash
# `config` only renders each stack, never starts it, so this is safe
# to run against a host that already has a stack up.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
compose_dir="$repo_root/compose"
preview_name=pr-0
preview_host=pr-0.dev.pypsa.org

# The five services every stack runs, beside the test-only fixtures.
core_services='["api", "exec-host", "postgres", "redis", "worker"]'
test_services='["dex", "fakellm", "gitserver", "slurm"]'

check() {  # check <label> <compose-args...>
  local label=$1
  shift
  local rendered
  rendered=$(mktemp)
  # `-I` keeps repo imports out, the checkers are stdlib only.
  if docker compose "$@" config --format json >"$rendered" \
      && python3 -I "$repo_root/scripts/check_exec_host_isolation.py" "$rendered" \
      && python3 -I - "$rendered" "$core_services" "$test_services" <<'PY'
import json
import sys

services = set(json.load(open(sys.argv[1]))["services"])
core = set(json.loads(sys.argv[2]))
extra = services - core - set(json.loads(sys.argv[3]))
if extra or core - services:
    sys.exit(f"services differ from the five: extra {sorted(extra)}, missing {sorted(core - services)}")
PY
  then
    echo "OK: $label"
    rm -f "$rendered"
  else
    echo "FAILED: $label" >&2
    rm -f "$rendered"
    exit 1
  fi
}

check dev \
  -f "$compose_dir/compose.yaml" --env-file "$compose_dir/.env.local"

check test \
  -f "$compose_dir/compose.yaml" -f "$compose_dir/compose.test.yaml" \
  -f "$compose_dir/compose.fakellm.yaml" --env-file "$compose_dir/.env.local"

check isolated \
  -f "$compose_dir/compose.yaml" -f "$compose_dir/compose.test.yaml" \
  -f "$compose_dir/compose.fakellm.yaml" -f "$compose_dir/compose.headless.yaml" \
  --env-file "$compose_dir/.env.local"

# KVM_GID=0 so this renders on any host, including ones with no /dev/kvm.
KVM_GID=0 \
  check microvm \
  -f "$compose_dir/compose.yaml" -f "$compose_dir/compose.test.yaml" \
  -f "$compose_dir/compose.fakellm.yaml" -f "$compose_dir/compose.microvm.yaml" \
  --env-file "$compose_dir/.env.local"

# The overlay's build context needs no rendering here (`config` never builds
# an image). backends.slurm.yaml is a bind-mounted file compose never reads,
# so its ${SLURM_FIXTURE_USER} needs nothing exported for the render.
check slurm \
  -f "$compose_dir/compose.yaml" -f "$compose_dir/compose.test.yaml" \
  -f "$compose_dir/compose.fakellm.yaml" -f "$compose_dir/compose.slurm.yaml" \
  --env-file "$compose_dir/.env.local"

# Distinct project name so this never collides with a running dev/test stack.
labels_file=$(mktemp)
trap 'rm -f "$labels_file"' EXIT
# Substitute with sed, not envsubst, since envsubst needs gettext, not guaranteed on a dev machine (e.g. stock macOS).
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

PYPSA_APP_IMAGE=ghcr.io/lkslab/pypsa-app:check \
PREVIEW_HOST=$preview_host \
PREVIEW_NAME=$preview_name \
KVM_GID=0 \
SANDBOX_TAG=check \
  check preview-sandbox \
  -p "pypsa-$preview_name" \
  -f "$compose_dir/compose.yaml" -f "$compose_dir/compose.test.yaml" \
  -f "$compose_dir/compose.preview.yaml" -f "$compose_dir/compose.dev.yaml" \
  -f "$compose_dir/compose.preview-sandbox.yaml" \
  -f "$labels_file" --env-file "$compose_dir/.env.local"

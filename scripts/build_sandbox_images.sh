#!/usr/bin/env bash
# Builds the agent's sandbox image (Dockerfile's `sandbox` stage) and saves it
# as a Docker-loadable tarball at data/sandbox-images/sandbox.tar. Settings
# point the agent's microVM runtime at that tarball (loaded at boot) or at a
# registry reference; this script produces the tarball for local/dev use.
#
# Plural name: a later phase adds a second target's build here too.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
dockerfile="$repo_root/Dockerfile"
requirements="$repo_root/docker/sandbox/requirements.txt"
out_dir="$repo_root/data/sandbox-images"
tarball="$out_dir/sandbox.tar"

# `--check` exits 0 only when the tarball already reflects the current build
# inputs (newer than both the Dockerfile and the pinned requirements), so
# callers can skip a rebuild.
if [[ "${1:-}" == "--check" ]]; then
  if [[ -f "$tarball" && "$tarball" -nt "$dockerfile" && "$tarball" -nt "$requirements" ]]; then
    echo "up to date: $tarball"
    exit 0
  fi
  echo "stale or missing: $tarball" >&2
  exit 1
fi

mkdir -p "$out_dir"

docker buildx build \
  --target sandbox \
  --output "type=docker,dest=$tarball" \
  "$repo_root"

echo "sandbox image -> $tarball"

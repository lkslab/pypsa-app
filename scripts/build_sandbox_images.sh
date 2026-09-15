#!/usr/bin/env bash
# Builds the agent's sandbox image (Dockerfile's `sandbox` stage) and saves it
# as a Docker-loadable tarball at data/sandbox-images/sandbox.tar. Settings
# point the agent's microVM runtime at that tarball (loaded at boot) or at a
# registry reference; this script produces the tarball for local/dev use.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
dockerfile="$repo_root/Dockerfile"
requirements="$repo_root/docker/sandbox/requirements.txt"
out_dir="$repo_root/data/sandbox-images"
tarball="$out_dir/sandbox.tar"

case "${1:-}" in
"")
  ;;
--check)
  # Exits 0 only when the tarball already reflects the current build inputs
  # (newer than both the Dockerfile and the pinned requirements), so callers
  # can skip a rebuild.
  if [[ -f "$tarball" && "$tarball" -nt "$dockerfile" && "$tarball" -nt "$requirements" ]]; then
    echo "up to date: $tarball"
    exit 0
  fi
  echo "stale or missing: $tarball" >&2
  exit 1
  ;;
*)
  echo "unknown argument: $1" >&2
  exit 1
  ;;
esac

mkdir -p "$out_dir"

# Build into a temp file in the same directory, then move it into place: a
# build interrupted mid-write must never leave a fresh-mtime-but-truncated
# tarball behind for --check to wrongly call up to date.
tmp_tarball=$(mktemp "$out_dir/sandbox.tar.XXXXXX")
trap 'rm -f "$tmp_tarball"' EXIT

docker buildx build \
  --target sandbox \
  --output "type=docker,dest=$tmp_tarball" \
  "$repo_root"

mv "$tmp_tarball" "$tarball"
trap - EXIT

echo "sandbox image -> $tarball"

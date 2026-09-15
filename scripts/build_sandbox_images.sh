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
build_tag="pypsa-app-sandbox:build"
trap 'rm -f "$tmp_tarball"' EXIT

# The default `docker` buildx driver cannot export straight to a tarball
# (`--output type=docker,dest=...` errors with "Docker exporter is not
# supported for the docker driver"), which is the only driver available on a
# stock GitHub runner. Load the image into the local store, then `docker save`
# it — the tarball format `Image.load` expects is identical either way.
docker buildx build \
  --target sandbox \
  --tag "$build_tag" \
  --load \
  "$repo_root"

docker save "$build_tag" --output "$tmp_tarball"

# `mktemp` creates the temp file mode 0600, so the tarball would be readable
# only by the host builder uid. The agent container reads it bind-mounted as a
# non-root `appuser` whose uid differs from the builder's, so it must be
# world-readable; the image holds no secrets.
chmod 0644 "$tmp_tarball"

mv "$tmp_tarball" "$tarball"
trap - EXIT

echo "sandbox image -> $tarball"

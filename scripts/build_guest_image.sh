#!/usr/bin/env bash
# Builds the one microVM guest image (Dockerfile's `guest` stage, which
# carries both the workflow pixi toolchain and the assistant's baked tool
# stack under /opt/tools) and saves it as a Docker-loadable tarball at
# data-exec/guest-image/guest.tar. The exec host boots it for tool calls, dry
# runs and runs.
#
#   build_guest_image.sh [--check]
#
# GUEST_IMAGE_BUILDX_ARGS (optional, word-split) is appended to the buildx arguments.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
dockerfile="$repo_root/Dockerfile"
out_dir="$repo_root/data-exec/guest-image"
target=guest

check=0
for arg in "$@"; do
  case "$arg" in
  --check)
    check=1
    ;;
  *)
    echo "unknown argument: $arg" >&2
    exit 1
    ;;
  esac
done

tarball="$out_dir/$target.tar"
build_tag="pypsa-app-$target:build"

# The tool stack's own manifest and lock decide staleness alongside the
# Dockerfile, since a change to either changes what gets baked into the image.
inputs=(
  "$dockerfile"
  "$repo_root/docker/guest/tools/pixi.toml"
  "$repo_root/docker/guest/tools/pixi.lock"
)

if [[ "$check" == 1 ]]; then
  # Exits 0 only when the tarball already reflects the current build inputs
  # (newer than every one of them), so callers can skip a rebuild.
  fresh=1
  [[ -f "$tarball" ]] || fresh=0
  for input in "${inputs[@]}"; do
    [[ "$tarball" -nt "$input" ]] || fresh=0
  done
  if [[ "$fresh" == 1 ]]; then
    echo "up to date: $tarball"
    exit 0
  fi
  echo "stale or missing: $tarball" >&2
  exit 1
fi

mkdir -p "$out_dir"

# Build into a temp file in the same directory, then move it into place: a
# build interrupted mid-write must never leave a fresh-mtime-but-truncated
# tarball behind for --check to wrongly call up to date.
tmp_tarball=$(mktemp "$out_dir/$target.tar.XXXXXX")
trap 'rm -f "$tmp_tarball"' EXIT

# The default `docker` buildx driver cannot export straight to a tarball
# (`--output type=docker,dest=...` errors with "Docker exporter is not
# supported for the docker driver"), which is the only driver available on a
# stock GitHub runner. Load the image into the local store, then `docker save`
# it — the tarball format `Image.load` expects is identical either way.
# shellcheck disable=SC2086 # the extra args are meant to word-split
docker buildx build \
  --target "$target" \
  --tag "$build_tag" \
  --load \
  ${GUEST_IMAGE_BUILDX_ARGS:-} \
  "$repo_root"

docker save "$build_tag" --output "$tmp_tarball"

# `mktemp` creates the temp file mode 0600, so the tarball would be readable
# only by the host builder uid. The exec-host container reads it bind-mounted as a
# non-root `appuser` whose uid differs from the builder's, so it must be
# world-readable; the image holds no secrets.
chmod 0644 "$tmp_tarball"

mv "$tmp_tarball" "$tarball"
trap - EXIT

echo "$target image -> $tarball"

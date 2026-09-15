#!/usr/bin/env bash
# Builds one microVM guest image (Dockerfile's `sandbox` or `runner` stage)
# and saves it as a Docker-loadable tarball at data/sandbox-images/<target>.tar.
# `sandbox` (the default) is the agent's per-tool-call image; settings point
# the agent's microVM runtime at that tarball (loaded at boot) or at a registry
# reference. `runner` is the prototype workflow-run image the feasibility
# spike boots by hand; nothing in the stack consumes it yet.
#
#   build_sandbox_images.sh [--check] [sandbox|runner]
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
dockerfile="$repo_root/Dockerfile"
out_dir="$repo_root/data/sandbox-images"

check=0
target=sandbox
for arg in "$@"; do
  case "$arg" in
  --check)
    check=1
    ;;
  sandbox | runner)
    target=$arg
    ;;
  *)
    echo "unknown argument: $arg (targets: sandbox, runner)" >&2
    exit 1
    ;;
  esac
done

tarball="$out_dir/$target.tar"
build_tag="pypsa-app-$target:build"

# The build inputs whose mtime the --check compares against. The runner stage
# has no requirements file, so the Dockerfile alone decides.
inputs=("$dockerfile")
if [[ "$target" == sandbox ]]; then
  inputs+=("$repo_root/docker/sandbox/requirements.txt")
fi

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
docker buildx build \
  --target "$target" \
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

echo "$target image -> $tarball"

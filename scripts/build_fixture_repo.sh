#!/usr/bin/env bash
# Builds the fixture Snakemake workflow into a bare git repo at
# data/fixture-repo/workflow.git, which compose/compose.test.yaml mounts read-only
# into the `gitserver` container and serves over dumb HTTP as
# http://gitserver/workflow.git.
#
# Idempotent: the bare repo is discarded and rebuilt from scratch on every call.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
src_dir="$repo_root/tests/integration/fixtures/workflow"
out_dir="$repo_root/data/fixture-repo"
bare_repo="$out_dir/workflow.git"

# Rebuild the bare repo only, never out_dir itself. gitserver bind-mounts
# out_dir, so removing it invalidates the container's mount (stale inode, 404s
# until recreate). Keeping out_dir stable lets a rebuild go live with no restart.
mkdir -p "$out_dir"
rm -rf "$bare_repo"

work_dir=$(mktemp -d)
trap 'rm -rf "$work_dir"' EXIT

cp -R "$src_dir/." "$work_dir/"

# The make_network rule copies this committed fixture instead of depending on
# pypsa. One source of truth with the e2e suite.
mkdir -p "$work_dir/data"
cp "$repo_root/e2e/fixtures/network.nc" "$work_dir/data/network.nc"

# -b main so the bare clone's HEAD points at refs/heads/main and `git clone <url>`
# with no ref argument resolves it (that is all snakedispatch's keyed path does).
git -C "$work_dir" init --quiet -b main
git -C "$work_dir" add --all
# Fixed dates so a rebuild yields the same commit SHA, and a workdir cloned by an
# earlier run stays on the same history.
GIT_AUTHOR_DATE="2000-01-01T00:00:00Z" \
GIT_COMMITTER_DATE="2000-01-01T00:00:00Z" \
git -C "$work_dir" \
  -c user.name="pypsa-app fixtures" \
  -c user.email="fixtures@pypsa-app.invalid" \
  commit --quiet -m "fixture workflow"

# --no-hardlinks: the source is a temp dir that is about to disappear.
git clone --quiet --bare --no-hardlinks "$work_dir" "$bare_repo"

# Dumb HTTP has no server side. The client reads info/refs and objects/info/packs
# straight off nginx, so both must exist on disk. Packing first keeps the clone to
# a handful of requests instead of one per loose object.
git -C "$bare_repo" repack --quiet -a -d
git -C "$bare_repo" update-server-info
# Keeps those files current if anything ever pushes into this repo.
mv "$bare_repo/hooks/post-update.sample" "$bare_repo/hooks/post-update"
chmod +x "$bare_repo/hooks/post-update"

echo "fixture repo -> $bare_repo"

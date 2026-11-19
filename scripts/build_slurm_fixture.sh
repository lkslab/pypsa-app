#!/usr/bin/env bash
# Generates the SSH key material for the Slurm fixture container into
# data/slurm-fixture/: a client keypair for the slurm-ssh compute backend (and
# the smoke/integration suites) to connect with, a host keypair so the
# container's identity is stable across rebuilds, and the known_hosts entry
# pinning it. A compose overlay mounts data/slurm-fixture at /run/slurm-fixture
# (ro) in the container.
#
# Idempotent: the keypairs are skipped once generated, so a warm stack keeps
# its host identity across reruns; known_hosts is always rebuilt from the
# current host public key, so it can never drift from it.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
out_dir="$repo_root/data/slurm-fixture"

mkdir -p "$out_dir" "$out_dir/pixi-cache"

# The client keypair: what the slurm-ssh backend (and a human running the
# documented smoke) authenticates to the container with.
# CI hands the key to the image's appuser afterwards, so a rerun leaves its mode be.
if [[ ! -f "$out_dir/id_ed25519" ]]; then
  ssh-keygen -q -t ed25519 -N "" -C "slurm-fixture-client" -f "$out_dir/id_ed25519"
  chmod 600 "$out_dir/id_ed25519"
fi

# The host keypair: baked into /etc/ssh inside the container by entrypoint.sh,
# so the container's identity stays fixed instead of a fresh one generated
# (and re-trusted) on every start.
if [[ ! -f "$out_dir/ssh_host_ed25519_key" ]]; then
  ssh-keygen -q -t ed25519 -N "" -C "slurm-fixture-host" -f "$out_dir/ssh_host_ed25519_key"
fi
chmod 600 "$out_dir/ssh_host_ed25519_key"

# known_hosts pins hostname "slurm" (the container's own hostname), not an IP
# or a compose service name, so it stays valid regardless of how a caller
# reaches the container (compose network, HostKeyAlias from the host, ...).
# Rebuilt unconditionally, unlike the keypairs above: it is a pure function of
# the host public key, so this stays byte-identical run to run, but never goes
# stale if that key is ever regenerated on its own.
read -r key_type key_data _ < "$out_dir/ssh_host_ed25519_key.pub"
echo "slurm $key_type $key_data" >"$out_dir/known_hosts"

echo "slurm fixture key material -> $out_dir"

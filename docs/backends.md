# Compute backends

Which clusters a deployment can run workflows on, and how. `BACKENDS_FILE` names a YAML
file with a top-level `backends` list; each entry declares one compute backend by `type`.
This page covers the file format, what boot does with it, and the `slurm-ssh` backend in
full. See [docs/authorization.md](authorization.md) for who may pick a given backend once
it exists (`services/runs/dispatch.py::get_user_backends`, the allowlist).

## File location and boot sync

`BACKENDS_FILE` (setting `backends_file`) defaults to `backends.yaml` under `data_dir` in
either deployment mode. The compose stack sets it explicitly to
`/etc/pypsa-app/backends.yaml`, mounting `compose/backends.yaml` read-only into the `api`
and `prefect-worker` containers at that path; local mode has no such override, so it reads
straight out of `data_dir/backends.yaml`. Pointing `BACKENDS_FILE` at a path that does not
exist fails boot outright; leaving it unset and having no file at the default location does
not, it just means zero backends configured (server mode with `RUN_RUNTIME=disabled`) or
the local sentinel alone (local mode, or server mode with a `RUN_RUNTIME` configured).

At boot, every parsed entry is upserted into the `compute_backends` table by `name`:
a name that already has a row updates its type and flips `is_active` back on, a new
name inserts an active row, and a row whose name is no longer present in the file is
deactivated (`is_active = False`), never deleted -- a run that still points at it keeps a
display name instead of losing its backend reference. Local mode always prepends a reserved
sentinel row, the in-process `local` backend, ahead of the file's own entries; server mode
prepends the same sentinel whenever `RUN_RUNTIME` is not `disabled`, so the `prefect-worker`
container executes those runs directly on its own host, running the runtime `RUN_RUNTIME`
names (`microvm` needs the container's own `/dev/kvm`; `unsafe-process` needs none), no
separate service needed. Turning `RUN_RUNTIME` back to `disabled` retires the row the next
time boot syncs, the same deactivation a removed file entry gets. A file entry is not
allowed to name itself `local` (`RESERVED_LOCAL_NAME`), and a duplicate name within the file
itself fails to load.

`unsafe-process` runs workflow code directly inside the `prefect-worker` container, with that
container's own environment (including `DATABASE_URL`) and network position, so it is for
dev/test/CI with trusted workflows only. `microvm` is the production runtime: the workflow
runs in an ephemeral guest with no access to the worker's environment or network.

## The `slurm-ssh` entry

A Slurm cluster reached over SSH by its login node, driven with the system `ssh`/`rsync`
binaries (the `backend` Dockerfile stage installs `openssh-client` and `rsync` for this).

| Field | Required | Description |
|---|---|---|
| `name` | yes | Unique backend name. |
| `type` | yes | `slurm-ssh`. |
| `host` | yes | The ssh target's hostname. A pinned login node, not a round-robin alias: `status`/`cancel`/`collect` re-derive everything from that same host's own control files and clock on every call, so a different node on a later connection would see a different (or missing) state. |
| `user` | yes | The ssh user. |
| `key_path` | yes | Private key file used to authenticate. |
| `known_hosts` | yes | A `known_hosts` file the connection is verified against (`StrictHostKeyChecking=yes`); an unknown or mismatched host key refuses the connection rather than prompting or trusting it. The hostname recorded in this file must match `host` exactly, since that is the name ssh looks up in it. |
| `remote_root` | yes | Directory on the login node under which each project workdir is mirrored, one subdirectory per workdir basename. Must be writable by `user`. |
| `pixi_path` | no (default `pixi`) | The `pixi` binary on the login node: a bare name resolved via the `PATH` of the non-interactive ssh command shell the run starts in, or a full path. A run's whole command is a single `ssh user@host '...'` invocation, so no login shell profile (`~/.profile`, `~/.bash_profile`) is ever sourced and a `PATH` addition living only there never applies; a full path is the safer choice. |
| `snakemake_args` | no (default `[]`) | Extra Snakemake CLI arguments prepended ahead of the run's own. This backend never injects `--executor slurm` or `--jobs N` itself, so both belong here (see the compose example below). |
| `partition` | no | Optional Slurm partition, passed through as `--default-resources slurm_partition=...` when set. |
| `account` | no | Optional Slurm account, passed through as `--default-resources slurm_account=...` when set. |
| `pull_exclude` | no (default `[]`) | Extra rsync filter patterns excluded from a run's pull-back, on top of the fixed excludes below. |

### `${VAR}` environment references

`host`, `user`, `key_path`, `known_hosts`, `remote_root`, `pixi_path`, `partition`,
`account`, and every element of `snakemake_args` and `pull_exclude` may reference
`${NAME}` environment variables (e.g. `user: ${HPC_USER}`), expanded from the app
process's own environment once the file is parsed. A reference to a variable that is not
set fails the file load, and so fails boot the same way a malformed entry does.

### `known_hosts`

Produce the file with `ssh-keyscan -t ed25519 <host>`, or by copying the host's key out of
an existing `known_hosts` on a machine that already trusts it. Either way, the hostname the
line names must be exactly the string configured as `host`; a mismatch (an IP where `host`
names a DNS name, or vice versa) makes `StrictHostKeyChecking=yes` refuse the connection
even though the key itself is correct.

### Sync excludes, both directions

Every push (workdir to mirror) and pull (mirror back to workdir) excludes the same fixed,
root-anchored set of paths, regardless of `pull`/`pull_exclude`:

```
/.pixi/
/.pypsa-app/
/.snakemake/conda/
/.snakemake/conda-archive/
/.snakemake/locks/
/.snakemake/shadow/
/.snakemake/auxiliary/
/.snakemake/iocache/
/.snakemake/source_cache/
/.snakemake/singularity/
/.snakemake/storage/
/.snakemake/log/
```

Only workflow content and results ever mirror; a run's own control state, caches and locks
stay local to whichever side produced them.

The pull also excludes `/.git`. The push carries the workflow's `.git` so rules that call
git on the cluster keep working, but nothing a cluster job writes there comes back to the
hub.

### `pull` and `pull_exclude`

Pulling a run's outputs back to the hub always excludes the fixed list above plus the
backend's own `pull_exclude` patterns. When a run asks for specific paths, those turn into
an rsync include allowlist (`--include=*/` plus one `--include=<pattern>` per requested
path, then a trailing `--exclude=*`) layered after the exclude list, so a requested path
still cannot reach around `pull_exclude` or the fixed excludes -- earlier rsync filter
rules win. The pull itself runs with `--update`: the hub's own copy of a path wins whenever
it is newer than the mirror's, and every such path is left alone rather than overwritten.
Those hub-newer paths come back as `skipped_paths` on the run, so which files were kept in
place is visible after the fact instead of silently discarded.

## Remote host requirements

The login node needs: a GNU userland (the status/tail probes use GNU-specific `stat -c`,
`find -printf` and similar, not available on BSD/macOS), `setsid`, `rsync`, a `pixi`
installation reachable at `pixi_path`, and a `remote_root` writable by `user`.

## Health probing and boot behavior

Boot never probes a configured backend: a `slurm-ssh` entry gets its `compute_backends`
row from the file alone, appears in `GET /api/v1/runs/backends`, and a user with access to it
can create a run against it, whether or not the login node is actually reachable right now.
That run is accepted and queued; it only fails once the run flow actually reaches the host,
and its first ssh call (a control-file `stat`) fails instead. `GET /health`'s `checks["runs"]`
reports the resolved run runtime this process is configured for (`RUN_RUNTIME`, pinned to
`unsafe-process` in local mode), not a probe of any backend -- a lying config fails the run
itself, not this check.

## Local mode

Local mode has no `slurm-ssh` use case of its own (runs execute in-process there), but the
same file format applies if `data_dir/backends.yaml` declares a `slurm-ssh` entry: it is
parsed and synced exactly like server mode, appended after the reserved `local` sentinel.

## Compose example

Mount the private key and `known_hosts` file as Docker secrets rather than bind-mounting
them from the repository, and reference `${HPC_USER}` from the environment instead of
hardcoding it:

```yaml
# compose/backends.yaml
backends:
- name: hpc
  type: slurm-ssh
  host: login.hpc.example.org
  user: ${HPC_USER}
  key_path: /run/secrets/hpc_ssh_key
  known_hosts: /run/secrets/hpc_known_hosts
  remote_root: /scratch/pypsa-app
  pixi_path: /usr/local/bin/pixi
  snakemake_args: ["--executor", "slurm", "--jobs", "4"]
  partition: standard
  account: my-account
  pull_exclude: ["resources/**"]
```

The key file under `/run/secrets` must be readable by the container's `appuser` (uid
1000): a compose `file:` secret is a bind mount that keeps the host file's own owner and
mode, and the entrypoint's ownership fix only reaches `/data`, never `/run/secrets`. Own
the host file by uid 1000 (or a group `appuser` belongs to) with mode `0600` before
mounting it; a key that `appuser` cannot read, or one world- or group-readable that ssh
refuses outright, both surface only as a `degraded` boot warning followed by a run that
fails at its first ssh call.

The run flow itself executes in `prefect-worker`, not `api`: it rebuilds the backend from
`BACKENDS_FILE` independently at run start, so both containers need the same environment
and secrets, or every Slurm run fails on the unset `HPC_USER` or a missing key file even
though `api` boots and lists the backend fine.

```yaml
# compose/compose.yaml, api and prefect-worker services
services:
  api:
    environment:
      HPC_USER: hpc-runner
    secrets:
    - hpc_ssh_key
    - hpc_known_hosts

  prefect-worker:
    environment:
      HPC_USER: hpc-runner
    secrets:
    - hpc_ssh_key
    - hpc_known_hosts

secrets:
  hpc_ssh_key:
    file: ./secrets/hpc_ssh_key
  hpc_known_hosts:
    file: ./secrets/hpc_known_hosts
```

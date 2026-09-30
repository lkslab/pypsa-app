# Compute backends

Which clusters a deployment can run workflows on, and how. `BACKENDS_FILE` names a YAML
file with a top-level `backends` list; each entry declares one compute backend by `type`.
This page covers the file format, what boot does with it, and the `slurm-ssh` backend in
full. See [docs/authorization.md](authorization.md) for who may pick a given backend once
it exists (`services/runs/access.py::get_user_backends`, the allowlist).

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
| `key_path` | yes | Private key file used to authenticate. A leading `~` expands on the app host, alongside `${VAR}`. |
| `known_hosts` | yes | A `known_hosts` file the connection is verified against (`StrictHostKeyChecking=yes`); an unknown or mismatched host key refuses the connection rather than prompting or trusting it. The hostname recorded in this file must match `host` exactly, since that is the name ssh looks up in it (for an ssh config alias, its `HostName`, see Local mode). A leading `~` expands on the app host, alongside `${VAR}`. |
| `remote_root` | yes | Directory on the login node under which each project workdir is mirrored, one subdirectory per workdir named `<basename>-<8 hex digest of the hub path>`, so two checkouts sharing a name never collide and a directory registered again at the same path reuses its mirror. A moved directory gets a fresh mirror, and the app never prunes the old one. Must be an absolute path writable by `user`, and a relative or `~` path fails the file load: the app shell-quotes it in every command it sends to the login node, so a `~` would never expand. |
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
set fails the file load, and so fails boot the same way a malformed entry does. `key_path`
and `known_hosts` then also expand a leading `~` against the app host's home directory.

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
installation reachable at `pixi_path`, and a `remote_root` writable by `user`. No root
access on the cluster is needed.

## Health probing and boot behavior

Boot never probes a configured backend: a `slurm-ssh` entry gets its `compute_backends`
row from the file alone, appears in `GET /api/v1/runs/backends`, and a user with access to it
can create a run against it, whether or not the login node is actually reachable right now.
That run is accepted and queued; it only fails once the run flow actually reaches the host,
and its first ssh call (a control-file `stat`) fails instead. `GET /health`'s `checks["runs"]`
reports the resolved run runtime this process is configured for (`RUN_RUNTIME`, pinned to
`unsafe-process` in local mode), not a probe of any backend -- a lying config fails the run
itself, not this check.

## Choosing a backend from chat

The assistant picks a backend by its `name`. Each turn lists the backends the user may run
on in the project instructions whenever there is more than one, the default marked, and the
`run_config` and `snakemake` (with `execute=True`) tools take one of those names as
`backend`. The app resolves it against the user's own list, so an unknown or restricted
name is refused with the same 403 as the human route. Left out, a run lands on the only
backend, else the local sentinel; with several non-local backends and no sentinel the run
is refused until one is named. Baselines and bundles resolve the same way but still run on
the local backend only.

## Local mode

Local mode reads `data_dir/backends.yaml`, parsed and synced exactly like server mode and
appended after the reserved `local` sentinel. An entry there uses the user's own key, and
tilde paths keep it portable across machines:

```yaml
# data_dir/backends.yaml
backends:
- name: hpc
  type: slurm-ssh
  host: hpc
  user: jdoe
  key_path: ~/.ssh/id_ed25519
  known_hosts: ~/.ssh/known_hosts_hpc
  remote_root: /scratch/jdoe/pypsa-app
  pixi_path: /home/jdoe/.pixi/bin/pixi
  snakemake_args: ["--executor", "slurm", "--jobs", "4"]
  pull_exclude: ["cutouts/", "data/", ".snakemake/"]
```

A passphrase-protected key works as long as the running ssh agent holds it: the connection
runs under `BatchMode=yes`, so ssh never prompts, but it still offers the agent's keys.

The system `ssh` reads `~/.ssh/config`, and OpenSSH applies the app's command-line options
to the destination only, never to a jump host. So a cluster reachable only through a jump
host gets a `Host` alias with `ProxyJump` there, and the entry names that alias as `host`:

```
# ~/.ssh/config
Host hpc
  HostName login.hpc.example.org
  ProxyJump gateway.example.org
```

The pinned `known_hosts` then carries the login node's key under the alias's resolved
`HostName`, while the jump host's own key lives in the default `~/.ssh/known_hosts`.

A registered directory (`pypsa-app ~/my-study`) may run on the entry. Its working tree is
pushed as-is, and after the run the app writes back what the cluster produced: the pull is
newer-local-wins (`--update`), so a file changed locally since the push is left alone and
listed as skipped, and it never deletes a local file. `.pypsa-app/` crosses in neither
direction. `pull_exclude` keeps bulk inputs such as cutouts, downloaded data and
`.snakemake/` on the cluster, which is the recommended setup for pypsa-eur.

## Compose example

A real cluster reaches a compose stack as one read-only directory mounted at the same path
in `api` and `prefect-worker`, holding the backends file, the private key and the
`known_hosts`, none of them in the repository. The persistent dev.pypsa.org stack does this
in `compose/compose.dev.yaml`:

```yaml
services:
  api:
    environment:
      BACKENDS_FILE: /etc/pypsa-app/cluster/backends.yaml
    volumes:
    - /etc/pypsa-app/cluster:/etc/pypsa-app/cluster:ro

  prefect-worker:
    environment:
      BACKENDS_FILE: /etc/pypsa-app/cluster/backends.yaml
    volumes:
    - /etc/pypsa-app/cluster:/etc/pypsa-app/cluster:ro
```

The entry names the other two files by their container paths, which are the host paths too:

```yaml
# /etc/pypsa-app/cluster/backends.yaml
backends:
- name: hpc
  type: slurm-ssh
  host: login.hpc.example.org
  user: ${HPC_USER}
  key_path: /etc/pypsa-app/cluster/id_ed25519
  known_hosts: /etc/pypsa-app/cluster/known_hosts
  remote_root: /scratch/pypsa-app
  pixi_path: /usr/local/bin/pixi
  snakemake_args: ["--executor", "slurm", "--jobs", "4"]
  partition: standard
  account: my-account
  pull_exclude: ["resources/**"]
```

The key must be readable by the container's `appuser`: a bind mount keeps the host file's
own owner and mode, and the entrypoint's ownership fix only reaches `/data`. Own the key by
uid 1000 with mode `0400`; a key `appuser` cannot read, or one group- or world-readable
that ssh refuses outright, surfaces only as a run that fails at its first ssh call. Place
the directory before the first deploy with the mount: Docker creates a missing bind source
as an empty root-owned directory, and a `BACKENDS_FILE` naming a missing file refuses to
boot.

The run flow itself executes in `prefect-worker`, not `api`: it rebuilds the backend from
`BACKENDS_FILE` independently at run start, so both containers need the same environment
and mount, or every Slurm run fails on an unset `HPC_USER` or a missing key file even
though `api` boots and lists the backend fine. `user` may equally be written literally.

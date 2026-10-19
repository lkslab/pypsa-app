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
and `worker` containers at that path; local mode has no such override, so it reads
straight out of `data_dir/backends.yaml`. Pointing `BACKENDS_FILE` at a path that does not
exist fails boot outright; leaving it unset and having no file at the default location does
not, it just means zero backends configured (server mode with `EXEC_RUNTIME=disabled`) or
the local sentinel alone (local mode, or server mode with an `EXEC_RUNTIME` configured).

At boot, every parsed entry is upserted into the `compute_backends` table by `name`:
a name that already has a row updates its type and flips `is_active` back on, a new
name inserts an active row, and a row whose name is no longer present in the file is
deactivated (`is_active = False`), never deleted -- a run that still points at it keeps a
display name instead of losing its backend reference. Local mode always prepends a reserved
sentinel row, the in-process `local` backend, ahead of the file's own entries; server mode
prepends the same sentinel whenever `EXEC_RUNTIME` is not `disabled`, so the `exec-host`
service executes those runs, running the runtime `EXEC_RUNTIME` names (`microvm` needs the
exec host's own `/dev/kvm`; `unsafe-process` needs none). Server mode therefore requires
`EXEC_HOST_URL` and `EXEC_HOST_SECRET` (the same secret the exec host is started with) whenever
`EXEC_RUNTIME` is not `disabled`. Turning `EXEC_RUNTIME` back to `disabled` retires the row the next
time boot syncs, the same deactivation a removed file entry gets. A file entry is not
allowed to name itself `local` (`RESERVED_LOCAL_NAME`), and a duplicate name within the file
itself fails to load.

`unsafe-process` runs workflow code directly inside the `exec-host` container, with that
container's own network position (it holds no database or Redis credentials), so it is for
dev/test/CI with trusted workflows only. `microvm` is the production runtime: the workflow
runs in an ephemeral guest with no access to the exec host's environment or network.

## The `slurm-ssh` entry

A Slurm cluster reached over SSH by its login node, driven with the system `ssh`/`rsync`
binaries (the `backend` Dockerfile stage installs `openssh-client` and `rsync` for this).

| Field | Required | Description |
|---|---|---|
| `name` | yes | Unique backend name. |
| `type` | yes | `slurm-ssh`. |
| `host` | yes | The ssh target's hostname. A pinned login node, not a round-robin alias: `status`/`cancel`/`collect` re-derive everything from that same host's own control files and clock on every call, so a different node on a later connection would see a different (or missing) state. |
| `user` | no | The ssh user. Absent, ssh's own config and default known_hosts decide, under `BatchMode`. |
| `key_path` | no | Private key file used to authenticate. Absent, ssh's own config and default known_hosts decide, under `BatchMode`. A leading `~` expands on the app host, alongside `${VAR}`. |
| `known_hosts` | no | A `known_hosts` file the connection is verified against (`StrictHostKeyChecking=yes`); an unknown or mismatched host key refuses the connection rather than prompting or trusting it. The hostname recorded in this file must match `host` exactly, since that is the name ssh looks up in it (for an ssh config alias, its `HostName`, see Local mode). Absent, ssh's own config and default known_hosts decide, under `BatchMode`. A leading `~` expands on the app host, alongside `${VAR}`. |
| `remote_root` | no (default `~/pypsa-app`) | Directory on the login node under which each project workdir is mirrored, one subdirectory per workdir named `<basename>-<8 hex digest of the hub path>`, so two checkouts sharing a name never collide and a directory registered again at the same path reuses its mirror. A moved directory gets a fresh mirror, and the app never prunes the old one. An absolute path writable by the cluster account, or one starting with `~`: `~` is resolved once against the login node's home, and every command the app sends then quotes the resolved path. A relative path fails the file load. |
| `pixi_cache_dir` | no | Shared package cache for the install job. Absent, the cache is node-local `/tmp`, because pixi's cache locks hang on BeeGFS. Set it on clusters with per-job tmpfs and a POSIX scratch (z3). Absolute or `~`-rooted like `remote_root`. |
| `snakemake_args` | no (default `[]`) | Extra Snakemake CLI arguments merged with the run's own. Sticky flags (`--set-resources`, `--set-threads`, `--set-scatter`, `--set-resource-scopes`, `--config`) merge per key, the run's value winning; everything else is passed through in order, the backend's ahead of the run's, after `--profile <name>`. The backend never injects `--executor slurm`, `--jobs N` or a partition or account itself; those come from the profile. A destructive or state-faking flag (`--unlock`, `--delete-*-output`, `--cleanup-*`, `--touch`, `--dry-run`, `--directory`) fails the file load; `--profile`, `--workflow-profile`, `--executor`, `--configfile` and `--logger`, which a run request may not carry, stay the backend's to set here. |
| `profile` | no (default `slurm`) | Name of the Snakemake profile on the cluster account, passed to Snakemake as `--profile <name>`. Resolved on the login node as `~/.config/snakemake/<name>` (honouring `XDG_CONFIG_HOME`), then `/etc/xdg/snakemake/<name>`; the first directory holding a `config.v8+.yaml` or `config.yaml` wins, `config.v8+.yaml` first as Snakemake 8 does. A profile shipped in the workflow goes through `snakemake_args: ["--workflow-profile", ...]` instead. See Snakemake profile below. |
| `default` | no (default `false`) | Marks the backend a run lands on when the request names none, on at most one entry. Without it, a run with several non-local backends must name one (see Choosing a backend from chat). |
| `config` | no (default `{}`) | Workflow config a study submission on this backend starts from, layered over the model profile's own and under the study's: the cluster's facts, such as its licensed solver and the threads, memory and runtime a solve should request. A study on a cluster also drops the profile's local `--cores 1`, leaving job and core counts to the Snakemake profile. Plain runs do not read it. |

### `${VAR}` environment references

`host`, `user`, `key_path`, `known_hosts`, `remote_root`, `pixi_cache_dir`, `profile`, and
every element of `snakemake_args` may reference
`${NAME}` environment variables (e.g. `user: ${HPC_USER}`), expanded from the app
process's own environment once the file is parsed. A reference to a variable that is not
set fails the file load, and so fails boot the same way a malformed entry does. `key_path`
and `known_hosts` then also expand a leading `~` against the app host's home directory.

### `known_hosts`

The file is needed only when `known_hosts` is set, which server mode always does: a
container has no `~/.ssh` of its own. Local mode leaves it unset and relies on the user
having connected to the host once by hand, so the key sits in the default
`~/.ssh/known_hosts`. Produce the file with `ssh-keyscan -t ed25519 <host>`, or by copying the host's key out of
an existing `known_hosts` on a machine that already trusts it. Either way, the hostname the
line names must be exactly the string configured as `host`; a mismatch (an IP where `host`
names a DNS name, or vice versa) makes `StrictHostKeyChecking=yes` refuse the connection
even though the key itself is correct.

### Snakemake profile

The cluster account carries the Snakemake profile that makes Snakemake submit to Slurm.
At `create`, before anything is pushed, the app looks the profile up over ssh and reads
its `config.v8+.yaml` or `config.yaml`. The profile must carry:

- `executor: slurm`
- `jobs`
- `default-resources` naming `slurm_partition` and `slurm_account`, as a list of
  `key=value` strings or a mapping. Only a bare word or a quoted literal counts; an
  expression such as `attempt*2` is ignored. The app reads these two to place the
  environment install job (below) where the workflow's own jobs run, and leaves either
  off the install `srun` when the profile does not name it (a cluster with a default
  partition and account needs neither).

```yaml
# ~/.config/snakemake/slurm/config.yaml on the cluster account
executor: slurm
jobs: 4
default-resources:
  - slurm_partition=standard
  - slurm_account=my-account
```

A profile found nowhere refuses the run with 422 before the push, with the reason
`Snakemake profile 'slurm' not found on <host>: create ~/.config/snakemake/slurm/config.yaml
under the cluster account, for example:` followed by a starter profile like the one above.

The CLI beats the profile, and per flag rather than per key: Snakemake turns profile entries
into argparse defaults, so a run's `--set-resources` replaces the profile's `set-resources`
list entirely, including its other keys. The app merges only its own two layers (the backend's
`snakemake_args` and the run's), never the profile's.

### Environment bootstrap

The cluster account needs no pixi. Each run's setup step, in the same wrapper script that
launches Snakemake, makes the environment ready first:

1. **pixi.** The binary lives at `<remote_root>/.pixi/bin/pixi`, pinned to the same version
   as the app's Docker image. When it is missing or reports a different version, it is
   downloaded from the pixi GitHub release (`curl` to a temp file, then `tar`, no thread pool) for
   the node's architecture (`x86_64` or `aarch64`), so a version bump in the app replaces
   it on the next run.
2. **Lockfile.** The workflow must ship a `pixi.lock`; the backend installs from the
   lockfile only.
3. **Environment.** `pixi install --locked` runs as a Slurm job, inside
   `srun --ntasks=1 --cpus-per-task=2 --time=60 --job-name=pypsa-app-env`, on the
   profile's partition and account. It is skipped while the marker
   `.pypsa-app/env-lock.sha256` in the mirror holds the hash of `pixi.lock` and the
   manifests (`pixi.toml`, `pyproject.toml`) and `.pixi/envs` exists.
4. **Readiness barrier.** After a fresh install, the login node runs
   `pixi run python -c pass` until it succeeds, every 5 seconds for at most 90 seconds
   (18 attempts), and only then writes the marker. The install job writes the environment
   from a compute node, and a parallel filesystem (BeeGFS on zecm) can take a moment to
   show it to the login node. If the window runs out, the marker stays unwritten, so the
   next run reinstalls instead of warm-starting into a broken environment.

The install is a job because a warm `pixi install` spawns enough threads to hit the login
node's per-user task cap (`TasksMax=500` on zecm) and crash. The install itself only runs
inside `srun`; the barrier's validating `pixi run` (no `--no-install`) is the one call allowed
to revalidate the env from the login node.

Warm-start runs skip revalidation: every later `pixi run` in the wrapper passes
`--no-install`, and the barrier never runs when the marker matches. A remote environment
mutated by hand is outside the contract.

By default the install job points `PIXI_CACHE_DIR` at `/tmp/pypsa-app-pixi-cache-$USER` on
the compute node. A home directory on a parallel filesystem (BeeGFS on zecm) leaves pixi
waiting forever on its package cache file locks, so the cache stays node-local and each
install downloads its packages afresh. That cost is paid only when the lockfile changes.
`pixi_cache_dir` overrides this with a shared path the job creates before `pixi install`
runs, so installs reuse downloads across runs and nodes. Set it where the cluster offers a
POSIX scratch that holds file locks (z3), never on a BeeGFS home.

The run log carries these lines:

```
[pypsa-app] installing pixi <version> to <remote_root>/.pixi/bin/pixi
[pypsa-app] pixi <version> ready at <remote_root>/.pixi/bin/pixi
[pypsa-app] installing the environment from the lockfile as a Slurm job
[pypsa-app] checking the installed environment is usable from the login node
[pypsa-app] environment matches the lockfile, skipping install
```

The first appears only when pixi is downloaded. The install line and the last line are
alternatives, and the check line follows the install line. A setup
failure ends the run as failed with one of these reasons:

- `pixi <version> could not be installed under the cluster account (see the run log)`
- `the workflow has no pixi.lock; the slurm-ssh backend installs environments from the lockfile only`
- `pixi install --locked exited with code <n> in the environment install job (see the run log)`
- `the freshly installed environment was not usable from the login node within <n> seconds after the install job (see the run log)`

### Sync excludes, both directions

Every push (workdir to mirror) and pull (mirror back to workdir) excludes the same fixed,
root-anchored set of paths, regardless of `pull`:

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
stay local to whichever side produced them. One exception on the push: when a run's
configfile lives under `.pypsa-app/` (a study submission's folded config, with its scenarios
file beside it), that one directory travels to the mirror; nothing else under `.pypsa-app/`
does.

The pull also excludes `/.git`. The push carries the workflow's `.git` so rules that call
git on the cluster keep working, but nothing a cluster job writes there comes back to the
hub.

### Retrieved inputs stay on the cluster

A workflow's profile (`backend/workflows/profiles/<id>.yaml`) declares the directories it
retrieves into rather than versions (`data/` and `cutouts/` for pypsa-eur), and the
cluster owns what lands there. The workflow is found by matching the basename of the
workdir's `origin` remote against the profiles,
so upstream and a fork both match.

- The pull excludes those roots outright, ahead of any `pull` allowlist, so a requested
  path cannot reach around them either.
- The push carries only tracked and untracked-not-ignored content under them. What git
  ignores there on the hub, such as a stale or truncated download, never overwrites the
  cluster's copy.
- The push's `--delete` never prunes them, so the cluster keeps its downloads even when the
  hub holds nothing under a root. A tracked file deleted on the hub therefore lingers on
  the cluster as an unused extra.

A workdir whose `origin` matches no profile, or that has none, keeps the full
round trip.

### `pull`

Pulling a run's outputs back to the hub always excludes the fixed list above. When a run asks for specific paths, those turn into
an rsync include allowlist (`--include=*/` plus one `--include=<pattern>` per requested
path, then a trailing `--exclude=*`) layered after the exclude list, so a requested path
still cannot reach around the fixed excludes -- earlier rsync filter
rules win. The pull itself runs with `--update`: the hub's own copy of a path wins whenever
it is newer than the mirror's, and every such path is left alone rather than overwritten.
Those hub-newer paths come back as `skipped_paths` on the run, so which files were kept in
place is visible after the fact instead of silently discarded.

## Workflow layout: `pypsa-app.yaml`

A workflow repo can declare which of its trees matter to the app in a root `pypsa-app.yaml`,
tracked alongside the workflow. It is read from the project's checkout when a run is created
and both lists are stored on the run. Two optional keys, each a list of strings; unknown keys
and wrong types are errors.

```yaml
pull:
  - /results/**
  - /logs/**
keep:
  - /benchmarks/
  - /.snakemake/
```

- `pull`: what a remote run brings back to the hub. Patterns use the same syntax as a run's
  `pull` (see [`pull`](#pull)), and the fixed sync excludes still apply first.
- `keep`: trees the cluster owns. The push protects each from its `--delete`, so a generated
  cache such as `benchmarks/` or `.snakemake/` survives the next push instead of being pruned
  because the hub never pulled it.

Precedence for `pull`: the run request's own `pull`, then the file's, then everything. `keep`
comes only from the file. With no file a run pulls everything and protects nothing. A file
that is malformed (invalid YAML, an unknown key, a non-list or non-string entry) refuses the
run with a 422 naming `pypsa-app.yaml` and the key, on every backend. The file is read and
stored on every run; the local backend stores the lists but acts on neither, since it has no
mirror to protect and nothing to pull.

A file the hub deletes under a `keep` tree stays on the mirror, since the push never prunes
there.

## Remote host requirements

The login node needs: a GNU userland (the status/tail probes use GNU-specific `stat -c`,
`find -printf` and similar, not available on BSD/macOS), `setsid`, `rsync`, `curl`, `tar`,
the Slurm client commands (`srun`, `squeue`, `scancel`, `sinfo`), a `remote_root` writable
by `user`, and the Snakemake profile described above. No root access on the cluster is
needed, and pixi need not be installed: the app bootstraps it.

Network: outbound https from the login node to `github.com` (the pixi release), and from
the compute nodes to `conda.anaconda.org` and `prefix.dev` (the packages the install job
fetches).

## Health probing and boot behavior

Boot never probes a configured backend: a `slurm-ssh` entry gets its `compute_backends`
row from the file alone, appears in `GET /api/v1/runs/backends`, and a user with access to it
can create a run against it, whether or not the login node is actually reachable right now.
That run is accepted and queued; it only fails once the run job actually reaches the host,
and its first ssh call (a control-file `stat`) fails instead. `GET /health`'s `checks["exec_host"]`
probes the exec host and reports its runtime (detail `unsafe-process` or `microvm <digest>`;
`EXEC_RUNTIME`, pinned to `unsafe-process` in local mode, where it is not probed), not a probe of any backend -- a lying config fails the run
itself, not this check.

## Choosing a backend from chat

The assistant picks a backend by its `name`. Each turn lists the backends the user may run
on in the project instructions whenever there is more than one, the default marked, and the
`run_config` and `snakemake` (with `execute=True`) tools take one of those names as
`backend`. The app resolves it against the user's own list, so an unknown or restricted
name is refused with the same 403 as the human route. Left out, a run lands on the entry
marked `default: true`, else the only backend, else the local sentinel; with several
non-local backends and no default the run is refused until one is named. Bundles resolve the same way but still run on
the local backend only.

## Local mode

Local mode reads `data_dir/backends.yaml`, parsed and synced exactly like server mode and
appended after the reserved `local` sentinel. An entry needs only the ssh alias:

```yaml
# data_dir/backends.yaml
backends:
- name: hpc
  type: slurm-ssh
  host: hpc
```

The system `ssh` resolves user, key and host key from `~/.ssh/config` and the default
`~/.ssh/known_hosts`, and the mirror lands under `~/pypsa-app` on the cluster. Two rules:

- Connect once by hand first (`ssh hpc`). The app runs ssh under `BatchMode=yes`, so an
  unknown host key refuses the connection instead of prompting.
- On a cluster with a quota-limited home, set `remote_root` to a scratch path.

A passphrase-protected key works as long as the running ssh agent holds it: ssh never
prompts under `BatchMode`, but it still offers the agent's keys.

The assistant can write the entry for you: ask it to add a cluster by its alias and it
calls `add_backend`, which probes `ssh <alias>` and `sinfo` from the app process, appends
the line above to `data_dir/backends.yaml` (keeping your comments and other entries as
they are), and makes the backend runnable at once, no restart needed. A failed probe
writes nothing and shows ssh's or Slurm's own message. It also reports whether the
Snakemake profile exists on the cluster, with a starter `config.yaml` when it does not.
The tool exists only in local mode.

The system `ssh` reads `~/.ssh/config`, and OpenSSH applies the app's command-line options
to the destination only, never to a jump host. So a cluster reachable only through a jump
host gets a `Host` alias with `ProxyJump` there, and the entry names that alias as `host`:

```
# ~/.ssh/config
Host hpc
  HostName login.hpc.example.org
  ProxyJump gateway.example.org
```

A registered directory (`pypsa-app ~/my-study`) may run on the entry. Its working tree is
pushed as-is, and after the run the app writes back what the cluster produced: the pull is
newer-local-wins (`--update`), so a file changed locally since the push is left alone and
listed as skipped, and it never deletes a local file. `.pypsa-app/` crosses in neither
direction. Retrieved inputs stay on the cluster as described above, built in for profiled
workflows.

### Pinning the key and host explicitly

An entry may still name everything itself, bypassing `~/.ssh/config`. Tilde paths keep it
portable across machines:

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
```

With an ssh config alias as `host`, the pinned `known_hosts` carries the login node's key
under the alias's resolved `HostName`, while a jump host's own key lives in the default
`~/.ssh/known_hosts`.

## Compose example

A real cluster reaches a compose stack as one read-only directory mounted at the same path
in `api` and `worker`, holding the backends file, the private key and the
`known_hosts`, none of them in the repository. The persistent dev.pypsa.org stack does this
in `compose/compose.dev.yaml`:

```yaml
services:
  api:
    environment:
      BACKENDS_FILE: /etc/pypsa-app/cluster/backends.yaml
    volumes:
    - /etc/pypsa-app/cluster:/etc/pypsa-app/cluster:ro

  worker:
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
  profile: slurm
```

The key must be readable by the container's `appuser`: a bind mount keeps the host file's
own owner and mode, and the entrypoint's ownership fix only reaches `/data`. Own the key by
uid 1000 with mode `0400`; a key `appuser` cannot read, or one group- or world-readable
that ssh refuses outright, surfaces only as a run that fails at its first ssh call. Place
the directory before the first deploy with the mount: Docker creates a missing bind source
as an empty root-owned directory, and a `BACKENDS_FILE` naming a missing file refuses to
boot.

The run body executes in the worker child, not `api`: it rebuilds the backend from
`BACKENDS_FILE` independently at run start, so both containers need the same environment
and mount, or every Slurm run fails on an unset `HPC_USER` or a missing key file even
though `api` boots and lists the backend fine. `user` may equally be written literally.

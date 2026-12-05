# Compute backends

Which clusters a deployment can run workflows on, and how. `BACKENDS_FILE` names a YAML
file with a top-level `backends` list; each entry declares one compute backend by `type`.
This page covers the file format, what boot does with it, and the `slurm-ssh` backend in
full. See [docs/authorization.md](authorization.md) for who may pick a given backend once
it exists (the allowlist).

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

The run-files store is the named compose volume `store`, mounted at `/data/store` in the api, worker
and exec host (`STORE_DIR` on the first two, `VM_STORE_DIR` on the exec host). Under `microvm` the
exec host builds hardlink views from it, which needs the store and the Snakemake cache each on one
filesystem the exec host can hardlink within, and it refuses to start when `VM_STORE_DIR` is unset
or a root fails that check.

## The `slurm-ssh` entry

The terms store, bucket, site tier, snapshot and proposal are defined in the [glossary](glossary.md).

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
| `pixi_cache_dir` | no | Package cache for the install job. Absent, `<remote_root>/.cache/pixi`, on the same filesystem as the env store so pixi hardlinks packages into each environment. Override it only when that filesystem misbehaves with pixi's cache file locks. Absolute or `~`-rooted like `remote_root`. |
| `snakemake_args` | no (default `[]`) | Extra Snakemake CLI arguments merged with the run's own. Sticky flags (`--set-resources`, `--set-threads`, `--set-scatter`, `--set-resource-scopes`, `--config`) merge per key, the run's value winning; everything else is passed through in order, the backend's ahead of the run's, after `--profile <name>`. The backend never injects `--executor slurm`, `--jobs N` or a partition or account itself; those come from the profile. A destructive or state-faking flag (`--unlock`, `--delete-*-output`, `--cleanup-*`, `--touch`, `--dry-run`, `--directory`) fails the file load; `--profile`, `--workflow-profile`, `--executor`, `--configfile` and `--logger`, which a run request may not carry, stay the backend's to set here. |
| `profile` | no (default `slurm`) | Name of the Snakemake profile on the cluster account, passed to Snakemake as `--profile <name>`. Resolved on the login node as `~/.config/snakemake/<name>` (honouring `XDG_CONFIG_HOME`), then `/etc/xdg/snakemake/<name>`; the first directory holding a `config.v8+.yaml` or `config.yaml` wins, `config.v8+.yaml` first as Snakemake 8 does. A profile shipped in the workflow goes through `snakemake_args: ["--workflow-profile", ...]` instead. See Snakemake profile below. |
| `default` | no (default `false`) | Marks the backend a run lands on when the request names none, on at most one entry. Without it, a run with several non-local backends must name one (see Choosing a backend from chat). |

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

The cluster account needs no pixi. A `slurm-ssh` backend runs over one ssh session through the same shell
backend the local runtimes use, so creating a job runs one sequence and the environment is made
ready there, before the job starts:

1. **Home probe.** Under the default `~/pypsa-app` root, the first ssh call of a backend is
   `printf %s "$HOME"` on the login node, once per transport, to resolve the `~`. When it prints
   nothing the run fails with `could not resolve the home directory on <host>`.
2. **Push.** The workdir goes onto its mirror (see Sync excludes below).
3. **Profile lookup.** The Snakemake profile is resolved on the login node, so a missing profile
   fails the run before anything is installed.
4. **pixi version check.** The binary lives at `<remote_root>/.pixi/bin/pixi`, pinned to the same
   version as the app's Docker image. When it is missing or reports a different version, it is
   downloaded from the pixi GitHub release (`curl` to a temp file, then `tar`) for the node's
   architecture (`x86_64` or `aarch64`), so a version bump in the app replaces it on the next run.
5. **Env store.** The workflow must ship a `pixi.lock`; environments install from the lockfile
   only. Each distinct lockfile-and-manifest hash gets one directory,
   `<remote_root>/envs/<hash>`, shared by every mirror and run with that hash. A `ready` file in
   it marks a finished install, and a run that finds it skips the install.
6. **Install.** Otherwise the run takes the lock by `mkdir` of `<remote_root>/envs/<hash>.lock`
   and stamps it with an owner token. The waiters poll until the `ready` file appears. The lock
   holder copies the lock files into the env directory and runs
   `pixi install --locked` as a Slurm job, inside
   `srun --ntasks=1 --cpus-per-task=2 --time=60 --job-name=pypsa-app-env`, on the profile's
   partition and account, under a remote `timeout` so an expired install is killed on the cluster
   and not only on the local ssh end. It writes `ready` only while its token still owns the lock.
   A lock older than the install deadline is reclaimed atomically by one waiter, and a failed
   install removes its half-built env directory. A failed install reports one short reason
   (`pixi install --locked failed for the workflow environment (exit N)` or `(timed out after N s)`)
   and logs the pixi output tail. A lock that stays held past the deadline, or is reclaimed
   mid-install, and an ssh failure during the pixi bootstrap are transient and retried; a
   symlinked lock file, a missing `pixi.lock`, a failed bootstrap command and a failed or
   timed-out install fail the run.
7. **Control files.** The git state, the logger plugin, the optional configfile and the wrapper
   script are written onto the mirror, under its `.pypsa-app/` control directory.
8. **Detach.** The wrapper starts under `setsid`, in the mirror.

The install is a job because a warm `pixi install` spawns enough threads to hit the login
node's per-user task cap (`TasksMax=500` on zecm) and crash. Every `pixi run` in the wrapper
passes `--no-install` against `<remote_root>/envs/<hash>`, so nothing after the install step
mutates the environment. A remote environment mutated by hand is outside the contract.

The install job points `PIXI_CACHE_DIR` at `<remote_root>/.cache/pixi`, which `create` makes
before `pixi install` runs. Slurm gives each job an empty `/tmp`, so a node-local
cache would be downloaded afresh on every install. The cache also has to share a
filesystem with the env store, or pixi copies packages into each environment instead of
hardlinking them. `pixi_cache_dir` overrides the path for a shared filesystem whose file
locks misbehave with pixi's cache.

The run log carries one line for the environment, from the wrapper:

```
[pypsa-app] environment <remote_root>/envs/<hash>
```

A setup failure raises at `create` and ends the run as failed with one of these reasons:

- `pixi <version> could not be installed under the cluster account`
- `the workflow has no pixi.lock; environments are installed from the lockfile only`
- `pixi install --locked failed for the workflow environment (exit <n>): <output tail>`
- `pixi install --locked failed for the workflow environment (timed out after <n> s)`
- `the environment install lock was reclaimed by another install`
- `another install of this environment did not finish in time`

### With a bucket configured

A server deployment has a bucket, and a `slurm-ssh` run there works from the project's snapshot
instead of syncing the workdir:

1. **Materialise.** Before Snakemake the wrapper materialises the project's current version onto
   the cluster's site tier. A file already on the cluster with the right hash is adopted, so a
   first run on an older mirror keeps its retrieved data and cutouts.
2. **Propose.** After Snakemake the wrapper walks the run's tree and writes the proposal and its
   new blobs into the control directory and the site tier. Delivery then uploads the blobs by
   presigned URL and posts the proposal to the hub, which merges it into the project's current
   version. Failed and cancelled runs propose what they produced.
3. **No collect.** The hub pulls nothing back, so there is no rsync stage, no collect and no
   index step, and `workdir-layout.yaml`'s `pull` is ignored.

`STORE_EXCLUDE` is the one way to keep paths out of the store. It takes fnmatch patterns, matched
as prefixes, and is added to the built-in exclusions (the engines' directories, `.pixi/` and
the runs' control directories under `.pypsa-app/`, so a run's control directory and its token never enter the store).

The cluster reaches the hub and the bucket directly. The worker passes it the hub's host from
`BASE_URL` and a per-run token, so `BASE_URL` must name an address the login node can reach over
https (plain http works only for a loopback host), and the bucket endpoint must resolve there too. SSH carries launching, polling, cancelling and the
delivery retry: when the bucket or the hub is down at the end of a run, the run turns terminal
with `published` `false`, the proposal file stays in the control directory, and a `proposal`
worker job re-runs the delivery over SSH until the hub lands it. Until then the hub refuses a new
run on the project. The hub takes a proposal only from a run that is live or pending publish, and it
accepts every pending run, so several runs of one project can each land, merged by path ownership.
A token of a published run, or of a run with nothing to publish, is refused with 403.

The sections below up to and including the bucket layout describe the bucket-less (local mode)
path: rsync stage, collect and index.

### Sync excludes, both directions

In local mode, every push (workdir to mirror) and pull (mirror back to workdir) excludes the same fixed,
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
stay local to whichever side produced them.

The pull also excludes `/.git`. The push carries the workflow's `.git` so rules that call
git on the cluster keep working, but nothing a cluster job writes there comes back to the
hub.

### Retrieved inputs stay on the cluster

The app's built-in workflow profile (not the Snakemake profile above) declares the directories it
retrieves into rather than versions (`data/` and `cutouts/` for pypsa-eur), and the
cluster owns what lands there. The roots come from the project's bound model, which the sync
finds through the identity stamp in the workdir.

- The pull excludes those roots outright, ahead of any `pull` allowlist, so a requested
  path cannot reach around them either.
- The push carries only tracked and untracked-not-ignored content under them. What git
  ignores there on the hub, such as a stale or truncated download, never overwrites the
  cluster's copy.
- The push's `--delete` never prunes them, so the cluster keeps its downloads even when the
  hub holds nothing under a root. A tracked file deleted on the hub therefore lingers on
  the cluster as an unused extra.

An unstamped workdir, or one whose project is bound to no model, keeps the full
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

### What reaches the hub

A collect pulls the run's outputs into the hub workdir, but a cluster mirror can hold far
more than that: cutouts, downloads and cached rule outputs the hub never pulled. After
every collect on a backend without shared storage, failed and cancelled runs included,
the worker writes a manifest of the mirror into the workdir's app directory. It lists each
file with its size, modification time and, once known, its SHA-256, and names the backend
and run it came from. The indexing runs one `find` over the mirror, leaving out the sync
excludes and the engines' directories. Hashing runs on the cluster and is remembered by
path, size and modification time. `FILES_INDEX_HASH_BUDGET` caps the seconds a collect
spends hashing, so it never waits on a large mirror. A file left unhashed is hashed on its
first fetch. Files behind cluster symlinks, such as the shared output cache, are listed
and fetched through the link (`rsync --copy-links`).

#### The shared output cache

Snakemake's output cache goes through the `pypsa-app` storage plugin, which the run wrapper
binds to a tier root: `<remote_root>/.cache` on a cluster, `<STORE_DIR>/tier` on the hub.
The hub tier is one directory beside the store's `.views/`, so a run VM binds it as one
mount and its renames out of `tmp/` stay on one filesystem.
The plugin claims `pypsa-app://` and, in this phase, takes only an empty host. Entries
are stored by content, so two keys with the same bytes cost one copy. The layout under the
tier root is the contract a storage plugin or bucket reads:

- `objects/<aa>/<sha256>`: one blob per distinct content, `<aa>` the hash's first
  two characters. Blobs are read-only (mode 0444) and nothing ever deletes one.
- `index/<key><ext>`: the pointer of a file entry, one line `<sha256> <size>\n`
  with the lowercase hex hash and the size in bytes. A directory entry gets a pointer tree
  `index/<key>/`, one pointer per regular file inside it, at the file's path within
  the entry. A pointer exists only once its blob does.

A cached output is an absolute symlink to its blob. Storing links the file into the store
as a hardlink and falls back to a copy when the filesystem refuses. Runs write no new
entries under `output-cache/`. A workflow whose Snakemake lacks the cache hook runs
without a cache and says so on the console. On a cluster only rules that run in the main
Snakemake process store, such as local rules: a job submitted to Slurm gets no bare
`--cache`. Any cached rule still hits, since the main process looks up the cache before
it submits a job.

Hub-side hashing reads a file's pointer first, and a link into `<remote_root>/.cache/objects` names its
own hash, so both serve the mirror links into the cache.

#### The shared tier

When a bucket is configured (`STORE_BUCKET_*`), the app serves a second tier over HTTP under
`/api/v1/store`, and the storage plugin reads and writes it. Blobs sit flat at `objects/<hash>`
in the bucket, and a pointer maps a name to blobs. Reads need no credential. Pointer writes and
uploads need the run's bearer token (`Authorization: Bearer <token>`), which is valid while the
run is live and for `RUN_TOKEN_GRACE` seconds after. A snapshot proposal also needs the token's run
to be live or pending publish. Without a bucket the routes do not exist.

`{name}` is `<key><ext>`: no `/`, not `.` or `..`, at most 255 characters. Tree paths are
relative POSIX paths without `..`. Hashes are lowercase hex sha256.

| Route | Answer |
| --- | --- |
| `GET /store/pointers/{name}` | `200 {"files": [{"path", "hash", "size"}], "created_at"}`, or `404`. A file is one entry with path `""`, a tree one entry per file. |
| `PUT /store/pointers/{name}` | Bearer. Body `{"files": [...]}`. `200 {"written": bool}`; `401` on a missing, unknown or expired token; `422` when a hash is absent from the bucket or its size differs; `409` when the name exists with other files (first writer wins, an identical rewrite gives `written=false`). |
| `GET /store/objects/{hash}` | `307` with `Location` a presigned GET when a public pointer names the hash and the bucket holds it, else `404`. |
| `POST /store/uploads` | Bearer or session. Body `{"hash", "size"}`. `{"state": "present"}` when the bucket holds the blob, `{"state": "single", "url"}` for a blob up to `STORE_PART_SIZE`, or `{"state": "chunked", "part_size"}` above it. |
| `POST /store/uploads/parts` | Bearer or session. Body `{"hash", "size", "parts": ["<sha256>", ...]}`. `{"urls": [url | null]}`, one presigned PUT per part, `null` where the part is already in the bucket. |
| `POST /store/uploads/complete` | Bearer. Body `{"hash", "size"}`. `200 {"state": "present"}`; `422`, with the object deleted, when the bucket's size differs. |

A blob up to `STORE_PART_SIZE` bytes (default 5 GiB, the AWS single-PUT limit) is one presigned
PUT to `objects/<sha256>`. A larger blob is chunked in two steps: the first call answers
`chunked{part_size}`, the client hashes each part, and `POST /store/uploads/parts` returns a presigned PUT
for each part. A presigned PUT needs the part's checksum up front, which is why negotiation takes
two steps. Each part is an ordinary `objects/<part sha256>` blob, and `complete` verifies the parts,
streams them once to check that they join to the blob's sha256, and writes the chunk list. Until #643, `GET /store/objects/{hash}` streams a chunked blob through
the api instead of redirecting. Each URL signs `x-amz-checksum-sha256`, so the PUT must send that
header with the base64 of the raw sha256 digest, and the bucket refuses bytes that do not hash to
the name they are stored under. The bucket must enforce the header: Garage ≥ 1.0 and AWS S3 do.
Pointer writes record the writing run and the tier `public`.

The storage plugin (standard library only) talks to these routes when the query
carries a host, `pypsa-app://<host>/<key><ext>`. The base URL is `https://<host>/api/v1/store`,
or `http://` for `localhost`, `127.0.0.1` and `::1`. On a local miss, `exists()` looks up the
pointer, fetches each missing blob without a credential into `tmp/<uuid>.part`, checks its hash
and size against the pointer, then moves it to `objects/<aa>/<hash>` and writes the local
pointer. Any failure there is a miss and the job rebuilds. `store_object()` stores locally, and
with a token (`SNAKEMAKE_STORAGE_PYPSA_APP_TOKEN`) uploads each blob and writes the pointer. The
first unreachable answer (a connection error, a timeout, a 5xx or any unexpected status) logs one
warning and the plugin stays local-only for the rest of the run; a PUT the bucket refuses counts as
one. A `422` keeps that output local with a warning
and the plugin stays online. It uploads nothing it fetched from a mirror.

#### Cluster stage and tier links (bridge until #805)

Outputs under a cluster's `.cache` tier are links, and so are the files the hub materialises from a
snapshot. The stage (push) rule is hash-aware. A tier link is skipped only when the mirror
manifest names its path with the link's own hash, read from the link target name with no hashing:
the cluster already holds those bytes. Every other tier link is pushed as content, because stage
adds `--copy-unsafe-links`, which sends absolute links as their referent and leaves git's relative
symlinks alone. Collect still excludes every tier link. At the run-end index step the hub evicts a
tier link whose hash equals the entry's previous hash when that entry's hash changes or the entry
disappears, so a stale fill link never survives an index and a differing hash always means the hub
authored the file. This is a bridge: #805 deletes the link patterns, the eviction, the rsync flag
and the fill job.

#### The bucket layout

The bucket is the source of truth for project content and the cache, and every key is a content
hash or a version, so nothing is ever overwritten with different bytes. Phase 4's `reindex`
rebuilds the database from the two index objects below.

- `objects/<sha256>`: a single blob, or one part of a chunked blob.
- `chunks/<sha256>`: the chunk list of a blob above `STORE_PART_SIZE`, keyed by the whole blob's
  hash: `{"size": <int>, "part_size": <int>, "parts": [{"hash": "<sha256>", "size": <int>}]}`.
- `projects/<project_id>/snapshots/<version:010d>.json`: the snapshot index of one version.
- `index/pointers/<tier>/<key>.json`: the cache pointer index of one name.

Both index objects are canonical JSON: keys sorted, no whitespace, files ordered by path, so equal
content gives equal bytes. Timestamps are ISO 8601.

Pointer index, `index/pointers/<tier>/<key>.json`:

```json
{"tier": "public", "key": "<name>", "run_id": "<uuid>" | null,
 "created_at": "<iso8601>",
 "files": [{"path": "<relpath or ''>", "hash": "<sha256>", "size": <int>}]}
```

Snapshot index, `projects/<project_id>/snapshots/<version:010d>.json`:

```json
{"project_id": "<uuid>", "version": <int>, "bundle_hash": "<sha256>" | null,
 "refs_digest": "<sha256>" | null, "origin_url": "<str>" | null,
 "pinned_ref": "<str>" | null, "run_id": "<uuid>" | null,
 "message_id": "<uuid>" | null, "cause": "run|turn|upload|write|backfill",
 "created_at": "<iso8601>",
 "files": [{"path": "<relpath>", "hash": "<sha256>", "size": <int>,
            "mtime_ns": <int> | null, "mode": <int> | null}]}
```

`bundle_hash` names the git bundle blob that carries the workdir's `.git` history, with
`refs_digest` fingerprinting its refs. The dev and test stacks run a single-node Garage
(`compose/garage/`) as this bucket, set up by the one-shot `garage-init` service. Production names
its own through `STORE_BUCKET_*`, which server mode requires.

#### The output cache dedup pass

Entries that older runs left under `<remote_root>/.cache/output-cache` keep a full copy per
cache key. The dedup pass stays on as a migration over them: each index runs it first, and
it moves those entries into the layout above. The engine's directory keeps only what
Snakemake wrote. Every old file becomes a hardlink of its blob, so each cache path reads the
same bytes as before and unpatched Snakemake keeps working. The pass walks only provenance keys
(64 hex characters), never the `tmp*` directories Snakemake is still writing. Each step
is atomic per file, so no lock is needed. A file that fails stays as it was, and the
pass moves on to the next one.

Before touching anything, the pass hardlinks one cache file into a temporary name. If
that fails, it skips the whole collect and logs why. The pass runs under the same
`FILES_INDEX_HASH_BUDGET` as the mirror's hashing, which gets what the pass leaves. A
pass cut by the budget resumes on the next collect, and a file it already linked is not
hashed again.

A manifest entry with no copy on the hub lists as `remote`, with its size and source
backend. Downloading it through the project or run output download route fetches it on
demand:

- At or under `FILES_INLINE_FETCH_MIB`, the request fetches the file and serves its bytes.
- Above that, the route answers 409 with state `remote`, as there is no background
  fetch yet. A file another request has been fetching for over 30 seconds also answers
  409 `remote`.
- Above `FILES_FETCH_CAP_MIB`, the route answers 413 with state `too_large`. Both limits
  apply to the summed size of the files one request brings over.
- A file the cluster no longer has answers 404 `missing`. While a run of the project is
  live, a file not on the hub answers 409 `live`.

A fetched file lands in the hub's content-addressed store at
`<STORE_DIR>/tier/objects/<aa>/<sha256>`, which defaults to a directory inside the data
directory. Objects are immutable, and nothing deletes a store object, a
mirror file or a cluster file. The workdir path becomes a symlink to the object, so a
second project holding the same bytes links to it without another transfer. If the
bytes that arrive differ from the recorded hash, the store keeps them under their real
hash and the fetch reports the mismatch.

Store links are hub-side state, so the sync leaves them alone. The push and the collect
both exclude every workdir path that is a store link. The push never sends the dangling
link, and its `--delete` keeps the mirror's real file. The collect never overwrites the
link with a plain copy.

## Workflow layout: `workdir-layout.yaml`

A workflow repo can declare which of its trees matter to the app in a root `workdir-layout.yaml`,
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

- `pull`: what a remote run brings back to the hub in local mode. With a bucket configured it
  is ignored, since the run proposes its whole tree
  (see [With a bucket configured](#with-a-bucket-configured)). Patterns use the same syntax as a
  run's `pull` (see [`pull`](#pull)), and the fixed sync excludes still apply first.
- `keep`: trees the cluster owns. The push protects each from its `--delete`, so a generated
  cache such as `benchmarks/` or `.snakemake/` survives the next push instead of being pruned
  because the hub never pulled it.

Precedence for `pull`: the run request's own `pull`, then the file's, then everything. `keep`
comes only from the file. With no file a run pulls everything and protects nothing. A file
that is malformed (invalid YAML, an unknown key, a non-list or non-string entry) refuses the
run with a 422 naming `workdir-layout.yaml` and the key, on every backend. The file is read and
stored on every run; the local backend stores the lists but acts on neither, since it has no
mirror to protect and nothing to pull.

A file the hub deletes under a `keep` tree stays on the mirror, since the push never prunes
there.

What the app shows about a run's inputs are files that run produced and this file lists under
`pull`. The app holds no reader keyed to a dataset and fetches no input data of its own, so a
workflow reaches the app through its own outputs and this file, with no workflow-specific code
in the app.

## Remote host requirements

The login node needs: a GNU userland (the status/tail probes use GNU-specific `stat -c`,
`find -printf` and similar, not available on BSD/macOS), `setsid`, `rsync`, `curl`, `tar`,
GNU `find`, `sha256sum`, `timeout`, hardlinks (`ln`) within `<remote_root>/.cache` for
the output cache dedup pass, the Slurm client commands (`srun`, `squeue`,
`scancel`, `sinfo`), a `remote_root` writable by `user`, and the Snakemake profile
described above. No root access on the cluster is
needed, and pixi need not be installed: the app bootstraps it.

Network: outbound https from the login node to `github.com` (the pixi release), and from
the compute nodes to `conda.anaconda.org` and `prefix.dev` (the packages the install job
fetches).

## Health probing and boot behavior

Boot never probes a configured backend: a `slurm-ssh` entry gets its `compute_backends`
row from the file alone, appears in `GET /api/v1/runs/backends`, and a user with access to it
can create a run against it, whether or not the login node is actually reachable right now.
That run is accepted and queued; it only fails once the run job actually reaches the host,
and its first ssh call fails instead: the `$HOME` probe under the default `~`-rooted `remote_root`, or the control-file `stat` for an absolute root. `GET /health`'s `checks["exec_host"]`
probes the exec host and reports its runtime (detail `unsafe-process` or `microvm <digest>`;
`EXEC_RUNTIME`, pinned to `unsafe-process` in local mode, where it is not probed), not a probe of any backend -- a lying config fails the run
itself, not this check.

## Choosing a backend from chat

The assistant picks a backend by its `name`. Each turn lists the backends the user may run
on in the project instructions whenever there is more than one, the default marked, and the
`run_config` tool takes one of those names as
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
`known_hosts`, none of them in the repository. A deployment adds an overlay like this on
`compose/compose.yaml`:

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
own owner and mode, and the image changes no ownership at boot. Own the key by
uid 1000 with mode `0400`; a key `appuser` cannot read, or one group- or world-readable
that ssh refuses outright, surfaces only as a run that fails at its first ssh call. Place
the directory before the first deploy with the mount: Docker creates a missing bind source
as an empty root-owned directory, and a `BACKENDS_FILE` naming a missing file refuses to
boot.

The run body executes in the worker child, not `api`: it rebuilds the backend from
`BACKENDS_FILE` independently at run start, so both containers need the same environment
and mount, or every Slurm run fails on an unset `HPC_USER` or a missing key file even
though `api` boots and lists the backend fine. `user` may equally be written literally.

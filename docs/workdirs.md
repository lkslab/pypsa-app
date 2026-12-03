# Project workdirs

A project's workdir *is* the workflow git checkout: repo content at the root, so a rule's
`results/output.txt` lists as `results/output.txt` with no prefix. The app never derives a
project directory from an id.

## Provisioned and registered

Provisioned projects live under `{projects_root}/{project_id}`. Registered projects (local mode,
`Project.path` set) use the user's own directory in place.

The app is a guest in a registered directory. Runs execute the working tree as-is on any backend
the user may use, with HEAD recorded per run, and git state is never mutated. The app's only writes
are:

- `.pypsa-app/` content;
- the `*.record/` directory it converts next to a network file (and, for an upload, the record in
  the project's `networks/` folder, plus the uploaded or opened source kept beside it as
  `networks/<stem><suffix>`: a hardlink of the app's staged file or a copy of a user's, deliberately
  not git-excluded since it is the project's input and its per-upload name would only accumulate
  exclude lines);
- the idempotent `.pypsa-app/` and `*.record/` lines in `.git/info/exclude`;
- after a run on a remote backend, the files that run produced, pulled newer-local-wins and never
  deleting anything local. This is the local-mode path: with a bucket configured, a cluster run
  proposes its tree to the hub instead (see [backends.md](backends.md#with-a-bucket-configured)).

Delete removes the rows and the `.pypsa-app/` dir inside a registered directory, nothing else.
Identity lives in `.pypsa-app/project.json`, so a moved directory reattaches to the same project
row on re-registration.

## Snapshots

The terms used here (store, bucket, snapshot, version) are defined in the [glossary](glossary.md).

In server mode every provisioned project is a versioned snapshot in the bucket, and the workdir is
a cache of it. A snapshot lists each file by path, content hash, size, mtime and mode, plus a git
bundle for the checkout's history. Content sits in `objects/<sha256>` (see
[backends.md](backends.md#the-bucket-layout)), so equal files cost one copy across versions and
projects. The walk excludes `.git/` (carried by the bundle), `.pixi/`, `.pypsa-app/state` and the
engine directories `.snakemake/{conda,conda-archive,storage,locks,shadow,iocache,source_cache,auxiliary,singularity}`.

Versions are strict: the next one is always the current version plus 1, and a stale or taken
version is refused with 409. A tree equal to the current snapshot publishes nothing, so a no-op
run and `publish-all` are idempotent.

**Publish points.** A change reaches the snapshot through a publish request, a row in
`store_publish_requests` with a cause: `run` (a run that touched the workdir ended), `turn` (an
assistant turn ended), `upload` (a file or network upload), `write` (a file write, a network
record, a study review or a fill) and `backfill` (`publish-all`). One worker `publish` job per
project consumes the requests under the project row lock, so a change between a walk and the job
marking done is never lost. The hub drives the snapshot library in-process; the HTTP routes under `/api/v1/store/projects/<id>/snapshots`
exist for phase 2 and #790.

**Pending.** A change not yet published is pending. `Run.published` is `false` for a run whose
publish is pending, `true` once it is in the snapshot, and null for a run that never touched the
workdir, which never blocks. While a project's latest run is unpublished, creating a new run
answers 409 `publish_pending`, and the response carries that run's id. Publish never gives up:
it backs off from 30 s doubling to 10 min with no attempts cap, because a bucket outage must cost
delay, never compute. It snoozes instead while a run is live on the project, and a new request
wakes a waiting job at once.

**Cluster runs.** A `slurm-ssh` run proposes its own tree. The hub merges the proposal by path
ownership: the run's paths win, every other path keeps the hub's current content. Rows for blobs of
at least `STORE_LAZY_MIN_BYTES` (16 MiB) stay lazy on the hub, and the files API fetches the blob
from the bucket when one is opened. A run whose proposal is not yet delivered has
`Run.published` `false`, blocks a new run on the project like any pending publish, and a
`proposal` worker job retries the delivery with the same backoff.

**Rebuilding.** Before a run or a turn, and at worker boot, a cold or stale workdir is rebuilt
from its snapshot (`ensure_current`): git-tracked files, everything under `.snakemake/` and
`.pypsa-app/` and `.snakemake_timestamp` files are copied, since Snakemake rewrites metadata in
place and git must see regular files, and every other file is a link into the tier. Downloaded
blobs are stamped 2000-01-01T00:00:00Z. A run on a rebuilt workdir finds its outputs and ends
up to date with zero jobs computed (`RunResponse.work`).

**Backfill.** `pypsa-app manage publish-all` (server mode) publishes every provisioned project's
existing workdir as a `backfill` snapshot, skipping registered projects and projects without a
workdir. Re-running it reports `unchanged`.

## App-owned state

App-owned state lives in a git-excluded `.pypsa-app/` inside the workdir, holding `project.json`,
per-run config files and the runner's per-run control files. Dot-prefixed paths never surface through the API. The database holds
every other fact the app coordinates on.

## Charts

Charts are not files and not rows: a chart is an inline definition (source, form, networks or
run files, query) that binds the networks or the run's files it draws from and renders live from
them, so no stored chart and no `figures/<id>/` bundle exists. Charts bound to a run's files are
covered in [runs.md](runs.md#input-charts).

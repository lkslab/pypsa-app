# Runs and runtimes

How workflow runs and assistant tool calls execute, the microVM runtime, and how to start a run
through the API.

## Runtimes

`EXEC_RUNTIME` (`compose/.env`) is one line feeding two containers: the `api` and the
`exec-host` both read it, and `/health` compares the api's expectation with the runtime the exec
host reports. The exec host is the one process that executes workflow runs and assistant tool
calls; the `api` and `worker` reach it over HTTP with `EXEC_HOST_SECRET`. The
setting defaults to `disabled` (fail-safe); `compose/.env` sets it to `unsafe-process` for
the self-host, dev and test stacks. Local mode pins
`unsafe-process` in process, with no exec host.

Under `microvm`, a project's records are mounted read-only into tool calls; under `unsafe-process`,
a live run makes every call refuse.

## KVM overlay

`compose/compose.microvm.yaml` is an opt-in overlay switching `EXEC_RUNTIME` to `microvm`, picked
up only on a host with `/dev/kvm`: `make dev` adds it when the device exists, and `KVM_GID= make dev`
forces the base stack even on a KVM host. A device owned by the host's root group (gid 0) makes
`make dev` refuse to boot: give `/dev/kvm` its own group, for example with the udev rule
`KERNEL=="kvm", GROUP="kvm", MODE="0660"`.

On a KVM host `make dev` boots the local `data-exec/guest-image/guest.tar` guest tarball (the dev overlay's `VM_IMAGE` wins), while the
self-host shape, base plus microvm, pulls `ghcr.io/lkslab/pypsa-app-vm:${PYPSA_APP_TAG}`. The
exec-host re-pulls a registry `VM_IMAGE` at every start, so a host following the moving `main`
tag gets the new guest with a restart.

The overlay gives the `exec-host` container, and only it, `/dev/kvm` and its group via
`group_add`; the `api` and `worker` containers get none (the overlay only mirrors `EXEC_RUNTIME`
into the `api` and `worker`). The microvm runtime opens the device without the container running
as root or gaining capabilities.
The image runs as `appuser` (uid 1000) from its first process, so the bind sources `make dev`
creates (`data/projects`, `data-exec/runner`) must be writable by uid 1000; on a Linux host whose
user has another uid, run `chown -R 1000:1000` on them once (CI does this for its runner).

## Pixi store

The `microvm` runtime keeps one pixi directory, `VM_PIXI_DIR` (plus the optional
`VM_DOWNLOAD_CACHE_DIR`), with two parts: `cache/`, the package cache, and `envs/`,
one installed environment per lock hash. It points the `exec-host` container, the only one that
holds it, at the `runner` named volume (the host-side `data-exec/runner/pixi` bind under `make dev`). `data-exec/` (guest image and
caches) sits beside `data/`, not inside it, because the api and worker mount the `data` volume (plus a `data/projects` bind under `make dev`) and
`make check-compose` rejects any other service that mounts those paths or the `runner` volume.

Only the install VM mounts the pixi directory read-write. Every other VM mounts `envs/`
read-only and no package cache, so a run or an agent tool call cannot change a shared
environment. The first run of a lock installs its environment once and concurrent callers wait
up to `VM_INSTALL_TIMEOUT` plus 60 s. A cold cache measured 48x slower installing a
workflow's conda env than a warm one.

microsandbox keeps no state outside the `exec-host` container (`/home/appuser/.microsandbox`), so
restarting the `exec-host` container ends every run and call VM (an in-container process restart, the
dev `watchfiles` reload, reattaches run VMs); restarting
`worker` ends none. A run VM the exec host cannot reattach is noticed by the
run job's monitor, which fails that run.

## Shared content store

Each run's output cache talks to the shared content store at `pypsa-app://<host>`. A hosted app with a
bucket mints a bearer token per run and passes it through a private (mode 0600) control file, so it
stays out of argv. A local install sets `UPSTREAM_URL` to the URL of a hosted app: its host goes
into the run, reads need no credential and the run has no token, so it never writes pointers or
uploads. With neither, the cache is local only.

## Execution

A run's page has an Execution tab and an Outputs tab. Execution is a depth chart of the run's jobs
with three tiers of detail, plus a console.

- **Glance.** One row per stage of the workflow (jobs of the same depth), one bar per job. The
  toolbar filters by rule, dims cached jobs and shows badges; the chart marks failed jobs. Hovering a
  row label shows the rule's jobs, how many were cached or failed, the longest wall time, peak
  memory and the rule count.
- **Peek.** Picking a bar opens a strip under its row with the job's status, rule, wildcards, wall
  time, threads and peak memory, then its input files, an arrow and its output files as cards. A
  failed job adds its error line. Details opens the sheet.
- **Inspect.** The job sheet slides in from the right with Summary (the job's facts and the folded
  traceback), Data (the same file cards), Log (the job's lines, Copy and a link to the log file)
  and Command (the shell command). The picked job is part of the page URL, so a link opens the
  same sheet target.
- **Console.** The toolbar button shows the line count and opens a bottom panel with the whole
  console, job numbers in the gutter. Picking a row scopes it to that row's jobs. It starts open
  while the run is live and closed otherwise.

A file card shows a figure slot, the kind, name and size. A file still on the hub shows Fetch,
a download in progress shows its progress, and an output a failed job removed says it was not
produced. Clicking a ready network opens it.

The Outputs tab lists the files the run produced, meaning outputs no later job consumed, grouped
by stage with the last stage first and networks leading each stage. Each card carries a "job N"
chip that opens that job's sheet on the Execution tab. The project's full file tree lives on the
project, not on the run.

## Bucket and snapshots

Server mode requires the bucket (`STORE_BUCKET_*`) and each project is published to it after
every change, see [workdirs.md](workdirs.md#snapshots). A finished run reports
`published: false` until its changes are in the snapshot, and a new run on that project answers
409 `publish_pending` until then. `work` on a run says what it did: `up_to_date` (it succeeded with
no job to execute), `jobs_computed` and `cache_hits`. The compose `projects` and `store` volumes
are a cache of the bucket until #790. The dev and test stacks bring their own Garage.

## Capacity

`EXEC_HOST_MAX_VMS` (default 4) caps run and call VMs together on the exec host. When the cap is
full, a tool call waits up to `EXEC_HOST_BUSY_WAIT` (default 30 s) for a slot and then answers 503,
while a run stays QUEUED and retries every 10 s.

A worker claims only the capacities in `WORKER_KINDS` (default `run,task`), at most `WORKER_RUNS` runs
and `WORKER_TASKS` short `task` jobs at once (default 2 each; 0 never claims that kind);
`WORKER_TURNS` caps assistant turns. A project has at most one
live job: a second run, or a workflow clone, on the same project waits QUEUED.

Compute backends themselves (`compose/backends.yaml`, `slurm-ssh`) are covered in
[backends.md](backends.md), and the terms they use (store, site tier, snapshot, proposal) in the
[glossary](glossary.md).

## Input charts

A chart can draw from files in a run's workdir instead of a network: NetCDF, GeoJSON and CSV. It
takes one of three forms:

- **grid**: a NetCDF variable drawn as cells;
- **geometry**: vector features drawn as polygons, points or lines;
- **table**: a CSV or NetCDF file drawn as a cartesian chart.

A chart can carry a window that frames and masks the figure. The window is either a bounding box
(west, south, east, north) or a GeoJSON file, optionally filtered by a feature property.

A file the hub cannot read yet leaves the figure pending, in one of these states:

- **remote**: the file is on a backend and is fetched when the figure is opened;
- **too large**: the file is over the fetch limit and is not brought to the hub;
- **missing**: no such file exists;
- **live**: a run holds the workdir, so the file cannot be read until it ends;
- **filling**: a background fill is bringing the file to the hub.

The run's Inputs board holds these figures. A pending figure re-renders once its file arrives.

## Creating runs via API

Runs are created via `POST /api/v1/runs/` with a JSON body. The `Accept: application/json` header
is required, otherwise the SPA catch-all serves HTML. Every run belongs to a project and executes in
that project's workdir. A project needs a workflow before its first run:
`POST /api/v1/projects/{id}/workflow` with `{"workflow": ...}` clones it in the background, then
poll `GET /api/v1/projects/{id}/workflow` until its status is `ready`. Key fields:

- `project_id` (required): UUID of the project the run belongs to
- `configfile`: path to a config file in the workflow repo
- `backend_id`: UUID of the compute backend (`GET /api/v1/runs/backends` lists them)

A **validation run** is a normal run using `config/test/config.validator.yaml` as the configfile,
a lightweight pypsa-eur config for quick validation. It is not a special app mode, just a config
choice.

In local mode auth is off and no auth header is needed; in server mode log in through
`POST /api/v1/auth/login` and send the session cookie.

```bash
# server mode: log in first
curl -c cookies.txt -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" -d '{"identifier": "...", "password": "..."}'
curl -X POST http://localhost:8000/api/v1/projects/<project-uuid>/workflow \
  -H "Accept: application/json" \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{"workflow": "https://github.com/PyPSA/pypsa-eur"}'
# poll GET /api/v1/projects/<project-uuid>/workflow until status is "ready"
curl -X POST http://localhost:8000/api/v1/runs/ \
  -H "Accept: application/json" \
  -b cookies.txt \
  -H "Content-Type: application/json" \
  -d '{"project_id": "<project-uuid>", "configfile": "config/test/config.validator.yaml", "backend_id": "<backend-uuid>"}'
```

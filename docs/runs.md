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

The `exec-host` container's `data/projects` mount carries every network record too, since a record is
a directory inside its project's workdir. Under `microvm`, every exec tool call and the
report-cell runner bind those records read-only at `<workdir>/<path>` from the policy's
`readonly_paths` (the mount table is the write policy), so they read a project's networks without
writing to them. Under `unsafe-process` a live run in the workdir makes every call refuse
(`workdir_readonly`).

## KVM overlay

`compose/compose.microvm.yaml` is an opt-in overlay switching `EXEC_RUNTIME` to `microvm`, picked
up only on a host with `/dev/kvm`. The Makefile probes
`KVM_GID := $(shell test -e /dev/kvm && stat -c %g /dev/kvm)` (GNU `stat`; empty, hence no
overlay, on any host without the device, including a Mac, where `stat -c` isn't even the right
flag) and adds `-f compose/compose.microvm.yaml` to `COMPOSE`/`COMPOSE_STACK`
whenever it is non-empty. The probe runs only when nothing already set `KVM_GID`, so an env var or
a command-line override wins: `KVM_GID= make dev` forces the base stack even on a KVM host. A
probe result of `0` (the device owned by the host's root group) makes `make dev` and
`make test-stack-up`, the goals that boot a stack, fail: give `/dev/kvm` its
own group, for example with the udev rule `KERNEL=="kvm", GROUP="kvm", MODE="0660"`. Every other
goal, including the render-only `make compose-config` and `make check-compose`, is unaffected.

The Makefile stacks the overlay between the base and the dev file, so on a KVM host `make dev`
boots the local `data-exec/guest-image/guest.tar` (the dev overlay's `VM_IMAGE` wins), while the
self-host shape, base plus microvm, pulls `ghcr.io/lkslab/pypsa-app-vm:${PYPSA_APP_TAG}`.

Where the overlay is in play, `make dev` and `make test-stack-up`
also depend on `make guest-image`, which calls the build script's own `--check` first so a tarball
already reflecting the current Dockerfile and pinned tool lock isn't rebuilt every time.

The overlay gives the `exec-host` container, and only it, `/dev/kvm` and its group via
`group_add`; the `api` and `worker` containers get none (the overlay only mirrors `EXEC_RUNTIME`
into the `api` and `worker`). The microvm runtime opens the device without the container running
as root or gaining capabilities.
The image runs as `appuser` (uid 1000) from its first process, so the bind sources `make dev`
creates (`data/projects`, `data-exec/runner`) must be writable by uid 1000; on a Linux host whose
user has another uid, run `chown -R 1000:1000` on them once (CI does this for its runner).

## Pixi store

The `microvm` runtime keeps one pixi directory, `VM_PIXI_DIR` (`runner.exechost.settings.VmSettings`, plus
the optional `VM_DOWNLOAD_CACHE_DIR`), with two parts: `cache/`, the package cache, and `envs/`,
one installed environment per lock hash. It points the `exec-host` container, the only one that
holds it, at the `runner` named volume (the host-side `data-exec/runner/pixi` bind under `make dev`). `data-exec/` (guest image and
caches) sits beside `data/`, not inside it, because the api and worker mount the `data` volume (plus a `data/projects` bind under `make dev`) and
`tools/check_compose.py` rejects any other service that mounts those paths or the `runner` volume.

Only the install VM mounts the pixi directory read-write. Every other VM mounts `envs/`
read-only and no package cache, so a run or an agent tool call cannot change a shared
environment. The first dry run or run of a new lock installs its environment once, in the
install VM, under a `flock` on `envs/<hash>.lock`; concurrent callers for the same lock wait
for that install instead of repeating it. Waiters poll every 2 s and give up after
`VM_INSTALL_TIMEOUT` plus 60 s. The kernel releases the lock when its holder crashes, so a
crashed install never blocks the hash, and the lock file stays in place. Once the environment is
ready the store deletes the project's own `.pixi`. A cold cache measured 48x slower installing a
workflow's conda env than a warm one.

microsandbox keeps no state outside the `exec-host` container (`/home/appuser/.microsandbox`), so
restarting the `exec-host` container ends every run and call VM (an in-container process restart, the
dev `watchfiles` reload, reattaches run VMs); restarting
`worker` ends none. A run VM the exec host cannot reattach is noticed by the
run job's monitor, which fails that run.

## Concurrency

`EXEC_HOST_MAX_VMS` (`runner.exechost.settings`, default 4) caps run and call VMs together on the
exec host, through one `VmCap` (`runner/vm/host.py`; VMs carry the label `pypsa-app.kind`
`run` or `call`). The two surfaces handle a full cap
differently: a tool call (`/calls/*`) waits up to `EXEC_HOST_BUSY_WAIT` (default 30 s) for a slot
and then answers 503; the job surface answers 503 at once, which surfaces as `BackendBusyError`,
and the run job's `launch` retries `create` every `Timing.busy_poll_seconds` (10 s), so the run stays
QUEUED.

Every run and every workflow clone is a row in the `jobs` table (`kind` `run` or `clone`), inserted
in the same transaction as the business row. Its `group_key` is `project:<id>`, so one project
has at most one live job: a second run, or a clone, on the same project waits QUEUED instead of
hitting a workdir-busy refusal. A partial unique index on held `group_key`s backs that. A worker
takes a job with `jobs.claim_job`, one query on both databases (`FOR UPDATE SKIP LOCKED` on
Postgres, `BEGIN IMMEDIATE` on SQLite) that skips groups already held. The claim sets the kind's
lease (30 s for a turn and a cell run, 60 s for a run and a clone), and the worker renews held
leases every 10 s (every 2 s for in-loop turns and cell runs); a worker that stops renewing loses
its jobs to the next claim. Lease writes belong to `backend/jobs.py`. A worker polls for work
every second. The commit that enqueues a job also nudges the workers, over the Redis pub/sub
channel `jobs` in server mode and an in-process event in local mode, so the next claim pass starts
at once. The poll is the source of truth and the nudge a hint: a lost nudge costs at most one
interval.

The `jobs` table has seven kinds, each with a lease and a carrier (a worker child process, or an
in-loop task in the worker itself):

| Kind | Lease | Carrier | Cap |
|---|---|---|---|
| `run` | 60 s | child | `WORKER_RUNS` |
| `clone` | 60 s | child | rides under `task` |
| `settle` | 60 s | child | rides under `task` |
| `reconcile` | 60 s | child | rides under `task` |
| `turn` | 30 s | in-loop | `WORKER_TURNS` |
| `cell_run` | 30 s | in-loop | `WORKER_CELL_RUNS` |
| `delivery` | 30 s | in-loop | rides under `turn` |

`settle` is a worker child that a terminal `transition()` on a bundle run enqueues; it writes the
verdict columns of the run's `StudyRun` row. `delivery` is an in-loop job beside `turn`, one per session with an
undelivered monitor wake; its body opens one `event` message and queues the reply turn. Only
`WORKER_KINDS` capacities (`run`, `task`, `turn`, `cell_run`) are configurable; `task` is a
capacity, not a job kind, and the kinds riding under a capacity are claimed whenever it is.

The periodic tick (`worker/tick.py`) runs three phases in order, each isolated so one failure never
skips the next: reap (stale owners, finished jobs), reconcile (stuck runs) and evaluate (settle the
monitors and enqueue a `delivery` job for each session with a pending wake).

A worker claims only the capacities in `WORKER_KINDS` (default `run,task`), at most `WORKER_RUNS` runs
and `WORKER_TASKS` short `task` jobs at once (default 2 each; 0 never claims that kind). A claimed run
is alive: the reconcile sweep (`services/runs/reconcile.py`) reads it as such, and only the run
job's own `launch` promotes it to RUNNING.

## Execution flow

Client → FastAPI → the run job (`worker/jobs/run.py`) → `ComputeBackend`. Every run, local or HPC,
is one claimed `run` job. The worker spawns a child process (`python -m pypsa_app.worker.child`)
for it, which loads the run row by id and executes four steps (prepare, launch, monitor,
finalize) over an async `ComputeBackend` protocol (`services/runs/compute/`) whose vocabulary is
runner's own pydantic models. The child runs the job under `asyncio.run`; SIGTERM cancels its task,
which the job turns into `WorkerStopping`. `ComputeAdapter` is the one async adapter over a job surface and a mirror. In server mode the
surface is an `ExecHostClient`, so the run executes on the `exec-host` process (`PUT/GET/POST/DELETE
/jobs/{id}`); in local mode it is an in-process `ShellBackend` over `ProcessTransport`, and a
slurm-ssh backend is a `ShellBackend` over `SlurmSshTransport`. The runner has three transports
(process, microVM, slurm-ssh) under that one `ShellBackend`. The worker child's adapter does the run's calls. The
api builds a fresh adapter per call through `compute_backend_for(row)` to cancel, delete a run, and
for the stuck sweep.

`ShellBackend` derives a job's status one way: an exit code, then the `cancelled` marker, then a
heartbeat younger than 60 s (running), then `is_alive` (queued), else exited. A job that never wrote
a heartbeat reads as "controller never started". `create` returns queued at once, and `launch`
promotes the row to RUNNING once it returns. The wrapper always writes the heartbeat.

`launch` and `monitor` only observe (the RUNNING move, events, console): `monitor`
tails the backend's console and event streams by byte offset, appending console text to the
app-side log (`services/runs/storage.py`) and projecting events onto `run_jobs` rows
(`services/runs/record.py`). The job computes its ending once, and `finalize` pulls the results
back while the worker keeps renewing the lease, then writes the job's one terminal status and fires
the callback. A terminal row therefore means the hub workdir holds the outputs, and a failed pull
settles FAILED. `finalize` stamps `telemetry_missing` on a job-reported terminal that produced no
events, the app-side backstop for a stream the wrapper contract could not guard.

The event stream is mandatory. The run wrapper probes that the Snakemake logger plugin loads in the
workflow environment before snakemake starts, and a run whose environment cannot load it fails with
that reason instead of running blind. Snakemake 9 is the floor. The stream is a versioned typed
contract that the plugin and the backend share. A header with another schema version stops
telemetry for that run and marks it `telemetry_missing` while the run finishes on its exit code, and
the parser logs and skips a single invalid line. The local backends resolve the environment through
the store before the probe (an install failure ends the run with its own install reason), runs and
dry runs use the store manifest with `--no-install`, slurm-ssh resolves it in the remote env store,
and every `pixi run` in the wrapper is `--no-install`, so nothing after the install step mutates the
environment.

The logger plugin attaches failure evidence and the scheduler job id to `job_error`, and the hub
classifies it into the cause taxonomy and stores the class on the job row. A `job_error` without
evidence falls back to hub-side tail scraping.

A cancel request sets `cancel_requested` on the run's open job row, which the run job reads on
every monitor tick and during the busy poll; the UI shows the run as "cancelling" until the job
settles it CANCELLED. A worker that dies mid-run stops renewing, its lease expires, and another
worker claims the job and resumes at `monitor`. The reconcile sweep
(`services/runs/reconcile.py`) is the only reconcile rule left: it fails a QUEUED run older than `RUN_MAX_QUEUE_AGE` while no live worker serves runs, and
enforces `RUN_MAX_DURATION`, writing `status_reason` on the forced
terminal it produces. The worker's tick calls it every `run_sync_interval`, and its health
(consecutive-failure escalation) lives on `app.state.tick_health`.

Every status change of an existing run row goes through `transition()` in
`services/runs/status.py`, a guarded conditional UPDATE, so exactly one writer wins and fires the
completion callback; a row settled by anyone else is a command the run job obeys by stopping its job.
Only the QUEUED insert in `dispatch.py` writes a status elsewhere.

Compute backends themselves (`compose/backends.yaml`, `slurm-ssh`) are covered in
[backends.md](backends.md).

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

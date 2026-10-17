# Runs and runtimes

How workflow runs and assistant tool calls execute, the microVM runtime, and how to start a run
through the API.

## Runtimes

`EXEC_RUNTIME` (`compose/.env.local`) is one line feeding two containers: the `api` and the
`exec-host` both read it, and `/health` compares the api's expectation with the runtime the exec
host reports. The exec host is the one process that executes workflow runs and assistant tool
calls; the `api`, `prefect-worker` and `agent` reach it over HTTP with `EXEC_HOST_SECRET`. The
setting defaults to `disabled` (fail-safe); `compose/.env.local` sets it to `unsafe-process` for
the dev and test stacks, and the preview overlay sets it explicitly. Local mode pins
`unsafe-process` in process, with no exec host.

The `exec-host` and `agent` containers' `data/projects` mount carries every network record too, since a record is
a directory inside its project's workdir, at the same absolute path `ProjectNetworkInfo.record_path`
stores. Under `microvm`, every exec tool call and the figure-script runner bind those records
read-only (the mount table is the write policy), so they read a project's networks without
writing to them. Under `unsafe-process` the same `MountPolicy` is enforced by path: while a run
is live in the workdir, `run` and `stream` are refused outright and `write_text` is refused by
path (`.pixi/**` and `.snakemake/**` stay writable, `.git/**` and `.pypsa-app/**` are always
refused).

## KVM overlay

`compose/compose.microvm.yaml` is an opt-in overlay switching `EXEC_RUNTIME` to `microvm`, picked
up only on a host with `/dev/kvm`. The Makefile probes
`KVM_GID := $(shell test -e /dev/kvm && stat -c %g /dev/kvm)` (GNU `stat`; empty, hence no
overlay, on any host without the device, including a Mac, where `stat -c` isn't even the right
flag) and adds `-f compose/compose.microvm.yaml` to `COMPOSE`/`COMPOSE_TEST`/`COMPOSE_ISO`
whenever it is non-empty. The probe runs only when nothing already set `KVM_GID`, so an env var or
a command-line override wins: `KVM_GID= make dev` forces the base stack even on a KVM host.

Where the overlay is in play, `make dev`, `make test-stack-up` and `make test-stack-up-isolated`
also depend on `make guest-image`, which calls the build script's own `--check` first so a tarball
already reflecting the current Dockerfile and pinned tool lock isn't rebuilt every time.

The overlay gives the `exec-host` container, and only it, `/dev/kvm` and `KVM_GID`; the `api`,
`prefect-worker` and `agent` containers get none (the overlay only mirrors `EXEC_RUNTIME` into
the `api` and `prefect-worker`).
`entrypoint.sh` adds `appuser` to a group sharing that gid (creating one if the host's doesn't
exist in the container) before dropping to it via `gosu`, so the microvm runtime opens the device
without the container running as root or gaining capabilities. It refuses to boot if
`KVM_GID=0` (the device owned by the host's root group) rather than put appuser in root.

## Pixi cache

The `microvm` runtime needs a warm pixi cache. One setting, `VM_PIXI_CACHE_DIR`
(`runner.settings.VmSettings`, plus the optional `VM_DOWNLOAD_CACHE_DIR`), points the `exec-host`
container, the only one that holds it, at the host-side `data-exec/runner/pixi-cache` bind mount. `data-exec/`
(guest image and caches) sits beside `data/`, not inside it, because the api and worker mount all
of `data/` and `scripts/check_exec_host_isolation.py` rejects any other service whose bind contains
those paths. A cold
cache measured 48x slower installing a workflow's conda env than a warm one. Warm it once with
`docker compose exec exec-host pixi install --manifest-path <workdir>/pyproject.toml`, or by
running a workflow once under `EXEC_RUNTIME=unsafe-process` first.

microsandbox keeps no state outside the `exec-host` container (`/home/appuser/.microsandbox`), so
restarting the `exec-host` container ends every run and call VM (an in-container process restart, the
dev `watchfiles` reload, reattaches run VMs); restarting
`prefect-worker` or `agent` ends none. A run VM the exec host cannot reattach is noticed by the
tick loop (`run_sync_interval`), which marks that run crashed.

## Concurrency

`EXEC_HOST_MAX_VMS` (`runner.exechost.settings`, default 4) caps run and call VMs together on the
exec host, through one `VmCap` (`runner/vmlifecycle.py`; VMs carry the label `pypsa-app.kind`
`run` or `call`). There is no host-wide Prefect lease. The two surfaces handle a full cap
differently: a tool call (`/calls/*`) waits up to `EXEC_HOST_BUSY_WAIT` (default 30 s) for a slot
and then answers 503; the job surface answers 503 at once, which surfaces as `ComputeBusyError`,
and the run flow's `launch` retries `create` every `BUSY_POLL_SECONDS` while bumping the row's
`heartbeat_at`, so the run stays QUEUED. Every run, on any runtime, also holds its project's
size-1 `project-run-<id>` limit (per-project serialization stays on Prefect's lease), so a second
run on the same project waits QUEUED instead of hitting a workdir-busy refusal.

A run waiting on that limit stays QUEUED and alive rather than blocking or crashing:
`limits.py` acquires it through explicit lease primitives (a per-attempt acquire timeout, a
background renewal while held, release by id) instead of Prefect's own `concurrency()` context
manager, and the run flow bumps the row's `heartbeat_at` every ~30s while it waits. The reconciler
(`services/runs/reconcile.py`) reads a fresh-heartbeat QUEUED row as alive and never promotes it to
RUNNING on Prefect's say-so alone; only the row's own `launch` step does that.

The lease id lives on the row (`Run.concurrency_lease_id`). When a flow dies mid-wait or mid-run,
the reconciler renews that stored lease before dispatching adoption, and the adoption flow resumes
holding the same slot rather than racing a fresh acquire against the dead flow's still-live lease.

## Execution flow

Client → FastAPI → the run flow (`tasks/run_flow.py`) → `ComputeBackend`. Every run, local or HPC,
is one Prefect flow run. The flow-run id is the run id, so the flow loads its own row instead of
being handed one, and executes the same four Prefect tasks (prepare, launch, monitor, finalize)
over a synchronous `ComputeBackend` protocol (`services/runs/compute/`) whose vocabulary is
runner's own pydantic models. `LocalComputeBackend` wraps an `ExecHostClient` in server mode, so
the run executes on the `exec-host` process over its job surface (`PUT/GET/POST/DELETE
/jobs/{id}`); in local mode it wraps an in-process `ShellBackend` over `ProcessTransport`. The api
process only ever constructs the adapter; the worker's per-flow instance does the calls.

`launch` and `monitor` only observe (the RUNNING move, events, console, heartbeats): `monitor`
tails the backend's console and event streams by byte offset, appending console text to the
app-side log (`services/runs/storage.py`) and projecting events onto `run_jobs` rows
(`services/runs/record.py`). The flow computes its ending once, and `finalize` pulls the results
back under a heartbeat inside the held lease, then writes the flow's one terminal status and fires
the callback. A terminal row therefore means the hub workdir holds the outputs, and a failed pull
settles FAILED. `finalize` stamps `telemetry_missing` on a job-reported terminal that produced no
events, the app-side backstop for a stream the wrapper contract could not guard.

The event stream is mandatory. The run wrapper probes that the Snakemake logger plugin loads in the
workflow environment before snakemake starts, and a run whose environment cannot load it fails with
that reason instead of running blind. Snakemake 9 is the floor. The local backends run
`pixi install` once per run before the probe (an install failure ends the run with its own install
reason), slurm-ssh installs through its setup fragment, and every `pixi run` in the wrapper is
`--no-install`, so nothing after the install step mutates the environment.

The logger plugin attaches failure evidence and the scheduler job id to `job_error`, and the hub
classifies it into the cause taxonomy and stores the class on the job row. A `job_error` without
evidence falls back to hub-side tail scraping.

The reconciler and the cancel service are the only other terminal writers. The tick loop
(`run_sync_interval`) is the crash net; it also enforces `RUN_MAX_QUEUE_AGE` and
`RUN_MAX_DURATION`, writing `status_reason` on the forced terminal it produces, and its health
(consecutive-failure escalation) lives on `app.state.tick_health`.

Every status change of an existing run row goes through `transition()` in
`services/runs/status.py`, a guarded conditional UPDATE, so exactly one writer wins and fires the
completion callback; a row settled by anyone else is a command the flow obeys by stopping its job.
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

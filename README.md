# PyPSA App

> [!WARNING]
> This project is in early development. Expect frequent breaking changes and bugs.

Self-hosted web application for analyzing and visualizing PyPSA networks, with modular
architecture designed to extend into workflow execution, network editing, optimization,
and custom integrations.

## Running the App

The frontend is served from the host: run `npm run build` once, or `npm run dev` for hot
reload. See [Frontend](#frontend) below.

The backend stack runs in Docker (Postgres, Redis, Prefect server + worker, Snakedispatch,
and the Python API). Backend source is bind-mounted with `--reload`, so edits are live.

**Requirements:** [Docker](https://docs.docker.com/get-docker/) with Compose

```bash
docker compose -f compose/compose.yaml --env-file compose/.env.local up --build
```

API docs available at [`http://localhost:8000/docs`](http://localhost:8000/docs).

The `Makefile` wraps the same command detached, with logs followed into `.compose.log`:

```bash
make dev     # start the stack + frontend watcher, wait until it answers (edits go live)
make down    # stop
make logs    # tail .compose.log
make check   # every check: ruff + mypy + pytest + oxlint + checked frontend build; run before committing

make test-stack-up     # boot the stack the integration tests run against
make test-integration  # black-box HTTP suite against that stack
make test-e2e          # Playwright browser journeys against that stack
make test-stack-down   # tear it down (-v, so the next boot starts empty)
```

The stack ships a stateless Snakedispatch launcher (process transport, `compose/snakedispatch.config.yaml`),
so the runs feature is enabled by default (`compose/backends.yaml`, mounted into the `api`
container and named by `BACKENDS_FILE` in `compose/compose.yaml`).

### Compute backends

`BACKENDS_FILE` points at a YAML file with a top-level `backends` list; each entry's `type`
picks one of two kinds:

- `launcher`: a remote Snakedispatch launcher reached over HTTP. Fields: `name`, `type`,
  `url` (must start with `http://` or `https://`).
- `slurm-ssh`: a Slurm cluster's login node reached over the system `ssh`/`rsync` binaries
  (both must be on the image, which is why the `backend` Dockerfile stage installs
  `openssh-client` and `rsync`). Fields:
  - `name`, `type`: as above.
  - `host`, `user`: the ssh target.
  - `key_path`: private key file used to authenticate.
  - `known_hosts`: a `known_hosts` file the connection is verified against
    (`StrictHostKeyChecking=yes`); an unknown or mismatched host key refuses the connection
    rather than prompting or trusting it.
  - `remote_root`: directory on the login node under which each project workdir is mirrored,
    one subdirectory per workdir basename.
  - `pixi_path`: the `pixi` binary on the login node, a bare name resolved via the login
    shell's `PATH` or a full path. Defaults to `pixi`.
  - `snakemake_args`: extra Snakemake CLI args prepended ahead of the run's own.
  - `partition`, `account`: optional Slurm partition/account, passed through as
    `--default-resources slurm_partition=... slurm_account=...` when set.
  - `pull_exclude`: rsync filter patterns excluded from a run's pull-back, on top of the
    fixed excludes below.

  `host`, `user`, `key_path`, `known_hosts`, `remote_root`, `pixi_path`, `partition`,
  `account` and every element of `snakemake_args`/`pull_exclude` may reference `${NAME}`
  environment variables (e.g. `user: ${HPC_USER}`), expanded from the process environment
  once the file is parsed; a reference to an unset variable fails the load.

  Every push (workdir to mirror) and pull (mirror back to workdir) excludes the same fixed,
  root-anchored set of paths, never mirrored either direction: `/.pixi/`, `/.pypsa-app/`,
  `/.snakemake/conda/`, `/.snakemake/conda-archive/`, `/.snakemake/locks/`,
  `/.snakemake/shadow/`, `/.snakemake/auxiliary/`, `/.snakemake/iocache/`,
  `/.snakemake/source_cache/`, `/.snakemake/singularity/`, `/.snakemake/storage/`,
  `/.snakemake/log/`. A pull additionally honors the backend's own `pull_exclude` patterns,
  and, when the run requests specific paths, an `--include=*/` plus one `--include=<pattern>`
  per requested path ahead of a trailing `--exclude=*` -- so a requested `pull` list is itself
  a set of rsync filter patterns, not literal paths.

See `compose/backends.yaml` for a commented `slurm-ssh` example with every field.

By default the assistant's tool calls run unsandboxed (`AGENT_EXEC_RUNTIME=unsafe-process` in
`compose/.env.local`, one line feeding both the `api` and `agent` containers) and runs execute
unsandboxed too (`local_runtime: unsafe-process` in `compose/snakedispatch.config.yaml`). On a
host with `/dev/kvm`, `compose/compose.sandbox.yaml` is an opt-in overlay that switches both to
per-call/per-run libkrun microVMs: it gives the `agent` and `snakedispatch` containers the KVM
device and group id, sets `AGENT_EXEC_RUNTIME=microvm` and `SNAKEDISPATCH_LOCAL_RUNTIME=microvm`,
and points each container at the guest image(s) it needs — the agent's tool-call sandbox
(`AGENT_SANDBOX_IMAGE`) plus, for both the launcher's runs and the agent's dry-run job class, the
run VM guest (`AGENT_RUNNER_IMAGE` / `SNAKEDISPATCH_IMAGE`, `data/sandbox-images/runner.tar`, the
Dockerfile's `runner` stage: pixi, git, CA certificates, no app code, no python interpreter).
`make sandbox-images` builds both tarballs (`sandbox.tar` and `runner.tar`); `make dev` picks the
overlay up automatically when `/dev/kvm` exists (`KVM_GID` in the `Makefile`); everywhere else the
base stack is unchanged. Force it off on a KVM host with `KVM_GID= make dev`.
`tests/snakedispatch/test_transport_microvm_kvm.py` boots the runner image in the `kvm` test suite.

The run VM's pixi and download caches (`AGENT_PIXI_CACHE_DIR`/`SNAKEDISPATCH_PIXI_CACHE_DIR`,
bind-mounted from `data/snakedispatch/pixi-cache` on the host) must be warm before the first VM
run: a cold cache measured 48x slower installing a workflow's conda env than a warm one. Warm it
with `docker compose exec snakedispatch pixi install --manifest-path <workdir>/pyproject.toml`, or
just run once with `local_runtime: unsafe-process` first. microsandbox's own state
(`/home/appuser/.microsandbox` inside each spawner container) is not persisted, so it dies with the
container: restarting `agent` or `snakedispatch` ends every run VM it held, and the reconcile
poller then marks those runs crashed. `RUN_VM_SLOTS`/`RUN_VM_PER_USER` cap how many run VMs may
exist on the host, and per user, at once; raising `RUN_VM_SLOTS` above a microvm launcher's own
`SNAKEDISPATCH_MAX_VMS` refuses to boot rather than overcommit the host. See `CLAUDE.md`'s Common
Commands section for more.

### Local mode

Single-user, no Docker: one process on SQLite with auth off. Starting it is the whole CLI.
See [docs/authorization.md](docs/authorization.md) for the instance/project role model
that server mode's auth enforces.
From a source checkout, build the frontend once first with
`cd frontend/app && npm install && npm run build` (installs from a wheel ship it prebuilt);
see the [Frontend](#frontend) section below.

```bash
uv run pypsa-app                 # serve at http://127.0.0.1:8000 and open a browser
uv run pypsa-app ~/my-study      # register a workflow checkout as a project, then serve
uv run pypsa-app ~/base.nc       # register a network file (.nc, .h5, .xlsx), then serve
uv run pypsa-app --no-browser --port 8080
uv run pypsa-app --info          # version, interpreter, and the data/database env vars
```

A registered directory is used in place, never copied; a registered network file is read where
it lies and converted into the app's own record, leaving the original untouched. The only
settings are `MODE` and `DATA_DIR` (`--data-dir` overrides the latter); everything else is
server-mode only.

Setting the standard `OTEL_EXPORTER_OTLP_ENDPOINT` env var makes the assistant export
OpenTelemetry traces — one `turn` span per assistant reply, tagged with the session and message
id, with pydantic-ai's model request and tool spans beneath it and prompt content included — over
OTLP/HTTP to that endpoint. Unset, nothing is configured and nothing is exported.

### Frontend

React + Vite SPA in `frontend/app/` (shadcn/ui, ECharts, TanStack Query).

**Development** (hot reload, proxies `/api` to `localhost:8000`):

```bash
cd frontend/app
npm install
npm run dev          # http://localhost:5173
```

**Production build** (emits into `src/pypsa_app/backend/static/app/`, which the
backend serves at `/` when present):

```bash
cd frontend/app
npm run build
```

**Regenerate API types** after backend schema changes:

```bash
uv run python scripts/dump_openapi.py
cd frontend/app
npx --package typescript@5.9.3 --package openapi-typescript@7.13.0 openapi-typescript ../../openapi.json -o src/lib/api/schema.d.ts
```

(A bare `npx openapi-typescript` breaks on the repo's pinned typescript 7 native preview.)

**Layout** (paths below relative to `frontend/app/`):

- `src/features/<domain>/` — one directory per domain (networks, projects, runs, reports,
  workspace, tables, assistant, admin, auth, settings, tasks, changes, map, …). Each exposes a
  curated `index.ts` barrel: named re-exports only, no `export *`. A module reached only through
  a dynamic `import()` (dialogs/confirms opened from `AppDialogs.tsx`, `WorkspaceShell`, lazy tab
  panels) stays off the barrel — re-exporting it statically would pull it into the main bundle
  and undo the code split. `features/tables` renders a network tab's component tables. `features/map`
  renders a network tab's map lens over three record-backed endpoints, `GET /networks/{id}/map` for
  geometry, `GET /networks/{id}/map/metrics` for PyPSA's capacity statistics per bus and carrier,
  and `GET /networks/{id}/map/frames` for per-step energy balance and flow. `features/reports`
  renders a report as one always-editable Tiptap document over a markdown body (`doc/` holds the
  editor seam and the directive node schema), autosaved on an 800ms debounce with conflict
  adoption and stash-and-recover on a failed save (`use-report-doc.ts`); new reports start from the
  sidebar Reports heading's plus button or the project overview's "New report" action, and the
  slash menu's Chart and Figure items (the latter backed by a picker dialog) insert plot content
  into the document.
- `src/components/` — cross-feature UI. `shell/` is the app chrome (`AppShell`, tab strip, URL
  sync, `AppDialogs.tsx` as the dialog host, see below); `niko-table/` is a vendored table
  subsystem exempted from some lint rules (see Lint below); `ui/` is shadcn primitives;
  `components/run-status` (`RunStatusBadge`/`RunStatusDot`/`RunProgress`) with `lib/run-status`
  (`RUN_STATUS_LABEL`) is the one place run state is worded and coloured.
- `src/stores/` — zustand client state: tabs, dialogs, auth, theme, workspace layout, file
  chooser, and more. `stores/auth.ts` (session state, session bootstrap) and
  `stores/auth-provider.tsx` (the `AuthProvider` component) live here rather than under
  `features/auth/` because shell chrome reads session state the same way it reads tabs and panels.
- `src/lib/` — leaf utilities; nothing under `lib/` imports from `features/`, and only
  `lib/api/queries/`, `lib/api/tasks.ts`, and `lib/open.ts` import from `stores/` — deliberately,
  since a write's consequences reach past the cache (deleting a network closes the tab pointing at
  it; a background task reports its own progress).
  - `lib/api/`: `client.ts` (openapi-fetch) is the HTTP boundary; `queries/` is the cached
    reads/writes — one file per domain plus `keys.ts` for cache-key factories — re-exported
    through the `queries/index.ts` barrel, which is what everything outside `lib/api/` imports
    (`@/lib/api/queries`). One call site is sanctioned to bypass it with the raw `api` client:
    `stores/auth.ts` (session bootstrap, decided before the query cache exists). `lib/api/tasks.ts`,
    the polling transport the task-backed mutations are built on, is not among the exceptions — it
    lives inside `lib/api/`.
  - `lib/storage.ts` is the one sanctioned direct-`localStorage` path (`readString`/`writeString`/
    `readJson`/`writeJson`): raw `localStorage` throws in a private window or on a full quota, so
    these helpers catch that and degrade to `null` / a no-op. zustand's `persist` middleware is the
    other sanctioned path; nothing else touches `localStorage` directly.
  - `lib/open.ts` — artifact navigation and project-membership logic (which tab an artifact opens
    into, whether one already exists for it); shared by six features plus the shell and the
    command palette, so it sits under `lib/`, not a single feature.

**Import rules:** cross-feature imports, and `components/shell/` importing from a feature, go
through the feature's barrel (`@/features/<domain>`); imports within the same feature are
relative, not through the barrel; dynamic `import()` — the shell's lazy dialogs, `App.tsx`'s lazy
routes, `editor-content.ts`'s lazy tab panels, `WorkspaceShell`/`NetworkLens`'s lazy sub-views —
always keeps deep paths so code splitting stays intact.

**Dialog host:** `components/shell/AppDialogs.tsx` + `stores/dialogs.ts` is the one dialog seam.
A `DialogRequest` (a discriminated union tagged by `kind`, carrying whatever the dialog needs — an
id, a label, a prefilled form) goes through `useDialogStore`; list pages, dock tools, the command
palette and the admin page all raise the same request and get the same dialog, wording and
effects. `AppDialogs.tsx` lazy-loads each dialog/confirm by kind, and is the one place
`components/shell/` is allowed to import from `features/`.

**Persisted stores:** zustand `persist`, four keys — `pypsa-workspace-layout` (recent projects,
expanded workdir directories), `pypsa-file-chooser` (last directory used), `pypsa-editor-tabs`
(open tabs per project), `pypsa-theme`. Raw `lib/storage.ts` keys: `pypsa-dev-banner-dismissed`,
`pypsa-version-cache`, and `pypsa-cols-*` (one per table, suffixed by the caller's own storage
key). These keys never change: there is no migration path for a browser's `localStorage`, so a
rename just loses whatever a returning user had stored under the old name.

**Error surfacing:** mutations declare their own success toast and `onError: showApiError`
(`lib/api/queries/shared.ts`); a component calling a query hook never catches an `ApiError` or
picks an invalidation key itself.

**Lint gate:** `npm run lint` runs `oxlint --deny-warnings` — zero warnings tolerated.
`.oxlintrc.json`'s `no-restricted-imports` rule bans `@/features/*/**` (its message points at the
barrel); overrides exempt test files, `niko-table/**` (`only-export-components`,
`exhaustive-deps` — an intentionally vendored subsystem), and the handful of files that legitimately
lazy-load deep feature paths for code-splitting.

**Fast Refresh:** component files export only components; constants/hooks/helpers live in
sibling `.ts` files (e.g. `ui/*-variants.ts`, `reports/use-report-doc.ts`, `stores/tab-context.ts`
vs `tab-providers.tsx`).

## Running Tests

**Requirements:** Python ≥ 3.13 + [uv](https://docs.astral.sh/uv/)

Install dev dependencies (first time only):

```bash
uv sync --extra dev
```

Run the test suite:

```bash
uv run pytest
```

With coverage:

```bash
uv run pytest --cov
```

Migration tests also run against Postgres if `TEST_POSTGRES_URL` is set:

```bash
TEST_POSTGRES_URL=postgresql://user:pass@localhost/testdb uv run pytest
```

The schema is kept in a single squashed Alembic revision. On a model change,
regenerate it rather than appending a migration:

```bash
make migration
```

This deletes the current revision and autogenerates a fresh one with the next
sequential id, then applies it to a throwaway database to prove it upgrades
cleanly. The app refuses to boot against a database whose schema has drifted or
that is stamped with an unknown revision, so recreate the database after
regenerating.

### Stack suites

The unit suite above needs nothing running. Two more suites need the Docker
compose stack:

| Suite | Where | Command |
|---|---|---|
| Black-box integration | `tests/integration/` | `make test-integration` |
| Browser e2e | `e2e/` (Playwright) | `make test-e2e` |

Boot the stack first with `make test-stack-up`, then run either suite against
it (a warm stack is re-runnable, so running one suite and then the other, or
running the same suite twice, is fine). Both suites drive the stack over HTTP
only, never importing the app or touching its database directly.

The stack's assistant talks to a scripted fake model instead of a real
provider, driven by one-line directives in the user turn: `!shell <command>`
runs a shell command as a tool call, `!python` (with the script on the
following lines) runs it as Python, and `!dryrun <configfile> [args...]` runs
a `snakemake --dry-run`-shaped tool call against the given config. This lets
the integration suite exercise the assistant's tool-calling path over HTTP
without a real LLM API key.

On a host that exposes `/dev/kvm` (nested virtualization), the test stack
comes up sandboxed: tool calls and workflow runs execute inside microVMs
instead of directly in the containers. Two environment variables key off
that:

- `PYPSA_APP_TEST_REQUIRE_SANDBOX=1` fails the sandbox-only tests instead of
  skipping them when the stack turns out not to be sandboxed — set it when
  you expect a sandboxed stack and want a silent fallback to fail loudly.
- `PYPSA_APP_TEST_LAUNCHER_CONTAINER=<container name>` opts into the
  docker-driven launcher-restart test, which restarts the named container
  with `docker restart` and expects the affected run to settle as CRASHED
  with a reason, then a fresh run in the same project to complete
  afterwards. It is skipped unless this is set, since it manages the stack
  directly rather than only talking to it over HTTP.

```bash
make test-stack-up
PYPSA_APP_TEST_REQUIRE_SANDBOX=1 PYPSA_APP_TEST_LAUNCHER_CONTAINER=pypsa-app-snakedispatch make test-integration
make test-e2e
make test-stack-down
```

## License

The PyPSA App is licensed under the `AGPL-3.0` license.

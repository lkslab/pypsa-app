# PyPSA App

> [!WARNING]
> This project is in early development. Expect frequent breaking changes and bugs.

Self-hosted web application for analyzing and visualizing PyPSA networks, with modular
architecture designed to extend into workflow execution, network editing, optimization,
and custom integrations.

## Running the App

The frontend is served from the host: run `npm run build` once, or `npm run dev` for hot
reload. See [Frontend](#frontend) below.

The backend stack runs in Docker (Postgres, Redis, a worker, and the Python
API). Backend source is bind-mounted with `--reload`, so edits are live.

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

Runs execute on the `exec-host` service (`EXEC_RUNTIME=unsafe-process` by default), so the runs
feature is enabled out of the box (`compose/backends.yaml`, mounted into the `api` and
`worker` containers and named by `BACKENDS_FILE` in `compose/compose.yaml`).

### Compute backends

`BACKENDS_FILE` points at a YAML file with a top-level `backends` list declaring the extra
clusters a deployment can run workflows on, alongside the reserved `local` entry every stack
gets for free: a `slurm-ssh` entry, a Slurm cluster's login node reached over the system
`ssh`/`rsync` binaries. See [docs/backends.md](docs/backends.md) for the full field reference,
boot sync semantics, `${VAR}` expansion, the sync excludes, and a compose example.
`compose/backends.yaml` carries a commented `slurm-ssh` example with every field.

The server stack runs two services of its own around Postgres and Redis, `api` and `worker`, plus the
`exec-host`. The `worker` runs the assistant's turns and the exec host executes both its
tool calls and workflow runs; the other two reach it over HTTP with `EXEC_HOST_SECRET`. By default they run
unconfined (`EXEC_RUNTIME=unsafe-process` in `compose/.env.local`, one line feeding the `api` and
`exec-host` containers). On a host with `/dev/kvm`, `compose/compose.microvm.yaml` is an opt-in
overlay that switches `EXEC_RUNTIME` to `microvm`, per-call/per-run libkrun microVMs: it gives the
`exec-host` container, and only it, the KVM device and group id, and configures it with the one
guest image it needs through one `VM_*` env surface (`runner.exechost.settings.VmSettings`):
`VM_IMAGE` (`data-exec/guest-image/guest.tar`, the Dockerfile's `guest` stage: pixi, git, CA
certificates, no app code, no python interpreter on the default PATH, plus a baked pixi env at
`/opt/tools` the assistant's tool-call jobs put ahead of it). `make guest-image` builds the one
tarball; `make dev` picks the overlay up automatically when `/dev/kvm` exists (`KVM_GID` in the
`Makefile`); everywhere else the base stack is unchanged. Force it off on a KVM host with
`KVM_GID= make dev`.
`tests/runner/vm/test_transport_kvm.py` boots the guest image in the `kvm` test suite.

The exec host's pixi directory and download cache (`VM_PIXI_DIR`/`VM_DOWNLOAD_CACHE_DIR`,
bind-mounted from `data-exec/runner` on the host) should be warm before the first VM run: a
cold cache measured 48x slower installing a workflow's conda env than a warm one. The first
dry run or run of a new lock installs its environment once into `VM_PIXI_DIR/envs`, and every
later VM reuses it; just run a workflow once to warm it. microsandbox's own state
(`/home/appuser/.microsandbox` inside the `exec-host` container) is not persisted, so it dies with
the container: restarting the `exec-host` container ends every run and call VM (an in-container process restart,
the dev `watchfiles` reload, reattaches run VMs), while
restarting `worker` ends none. `EXEC_HOST_MAX_VMS` caps run and call VMs
together on the host. See `AGENTS.md`'s Commands section for more.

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

A registered directory is used in place, never copied (a run on a remote backend writes its
results back into it, never overwriting a newer local file); a registered network file is read where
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
uv run python scripts/dump_openapi.py && scripts/generate_schema_types.sh
```

Both steps are enforced by pre-commit. The script pins typescript 5.9.3 because a bare
`npx openapi-typescript` breaks on the repo's typescript 7 native preview.

**Layout** (paths below relative to `frontend/app/`):

- `src/features/<domain>/` — one directory per domain (networks, projects, runs, reports,
  tables, assistant, admin, auth, settings, tasks, changes, map, …). Each exposes a
  curated `index.ts` barrel: named re-exports only, no `export *`. A module reached only through
  a dynamic `import()` (dialogs/confirms opened from `AppDialogs.tsx`, lazy tab panels) stays off
  the barrel, and a feature reached only that way may have none —
  re-exporting it statically would pull it into the main bundle and undo the code split.
  Each tab kind is one `features/<kind>/kind.ts` (networks, runs, reports); `features/map/fields.ts`
  declares the 12 lens fields with defaults and history mode. `features/tables` renders a network tab's component tables. `features/map`
  renders a network tab's map lens over four endpoints under `GET /projects/{id}/networks/map`: the
  bare path for geometry, `map/snapshots` for the snapshot axis, `map/sources` for the catalog of
  statistics and attributes the record can show, and `map/values` for one source's values per bus
  or branch, per step when it varies in time. `features/reports`
  renders a report as one always-editable Tiptap document over a markdown body (`doc/` holds the
  editor seam and the directive node schema), autosaved on an 800ms debounce with conflict
  adoption and stash-and-recover on a failed save (`use-report-doc.ts`); new reports start from the
  sidebar Reports heading's plus button or the project overview's "New report" action, and the
  slash menu's Chart item inserts a chart definition into the document.
- `src/workspace/` — the one tabbed surface: the engine behind `/projects/:projectId/*`. `kinds.ts`
  is the one table of tab kinds, `store.ts` the tab store, `codec.ts` the URL codec (`tabHref`,
  `resolveLocation`), `open.ts` the programmatic `openTab`, `UrlSync.tsx` the only writer of the
  router from the store; `EditorArea`, `EditorGroup`, `TabStrip`, `TabPage`, `SectionBar`,
  `Toolbar`, `WorkspaceShell` and `WorkspaceFrame` render it. One barrel, `index.ts`.
- `src/components/` — cross-feature UI. `shell/` is the app chrome only (`AppShell`, sidebar,
  breadcrumb bar, project switcher, explorer links, `AppDialogs.tsx` as the dialog host, see below); `ui/` is shadcn primitives;
  `components/run-status` (`RunStatusBadge`/`RunStatusDot`/`RunProgress`) with `lib/run-status`
  (`RUN_STATUS_LABEL`) is the one place run state is worded and coloured.
- `src/stores/` — zustand client state: dialogs, auth, theme, workspace layout, file
  chooser, and more (the tab store is `workspace/store.ts`). `stores/auth.ts` (session state, session bootstrap) and
  `stores/auth-provider.tsx` (the `AuthProvider` component) live here rather than under
  `features/auth/` because shell chrome reads session state the same way it reads panels.
- `src/lib/` — leaf utilities; nothing under `lib/` imports from `features/`, and only
  `lib/api/queries/` and `lib/open.ts` reach up into `workspace/`, and `lib/api/queries/reports.ts`
  into `stores/report-drafts` (listed debt in `src/test/layers.test.ts`) — deliberately, since a
  write's consequences reach past the cache (deleting a network closes the tab pointing at it).
  - `lib/api/`: `client.ts` (openapi-fetch) is the HTTP boundary; `queries/` is the cached
    reads/writes — one file per domain plus `keys.ts` for cache-key factories — re-exported
    through the `queries/index.ts` barrel, which is what everything outside `lib/api/` imports
    (`@/lib/api/queries`). One call site is sanctioned to bypass it with the raw `api` client:
    `stores/auth.ts` (session bootstrap, decided before the query cache exists).
  - `lib/storage.ts` is the one sanctioned direct-`localStorage` path (`readString`/`writeString`/
    `readJson`/`writeJson`): raw `localStorage` throws in a private window or on a full quota, so
    these helpers catch that and degrade to `null` / a no-op. zustand's `persist` middleware is the
    other sanctioned path; nothing else touches `localStorage` directly.
  - `lib/open.ts` — artifact navigation and project-membership logic (which tab an artifact opens
    into, whether one already exists for it); shared by six features plus the shell and the
    command palette, so it sits under `lib/`, not a single feature.

**Import rules:** `src/test/layers.test.ts` holds the layer order and fails on a violation.
Imports go downward only: `lib`/`hooks` < `components` root, `ui`, `data-table`, `chart` <
`stores` < `workspace` < `components/references`, `components/palette` < `features` <
`components/shell` < `App`/`main`. Type-only imports are not edges. The one permanent upward
edge is the registry: `workspace/kinds.ts` imports each `features/<kind>/kind.ts` deep, and a
`kind.ts` imports `@/workspace` as types only and lazy-loads its renderers. Listed debt, by unit:
#304 (`lib/registry/carriers` and `components/ui/sonner` read `stores/theme`), #306 (stores
`chat-drafts`, `first-chat-handoff`), #307 (`lib/api/queries/reports` reads `stores/report-drafts`,
a store that belongs to reports), #453 (`lib/open`, `lib/api/queries` and `stores/workspace-layout`
import `workspace`; `mobile-view` stays in `stores/`). `stores/` holds only `auth`,
`auth-provider`, `theme`, `dialogs`, `palette`, `breadcrumb`, `file-chooser` plus that debt.
Cross-feature imports, and `components/shell/` importing from a feature, go through the feature's
barrel (`@/features/<domain>`); imports within a feature are relative. Deep feature paths appear in
four files only: `App.tsx` (lazy routes and `WorkspaceShell`, which takes the chat panel as a render
prop so the engine imports no feature), `components/shell/AppDialogs.tsx` (lazy dialogs),
`workspace/kinds.ts` (the static registry edge above) and `features/networks/sections.tsx` (lazy
sub-views); the dynamic ones keep deep paths so code splitting stays intact.

**Dialog host:** `components/shell/AppDialogs.tsx` + `stores/dialogs.ts` is the one dialog seam.
A `DialogRequest` (a discriminated union tagged by `kind`, carrying whatever the dialog needs — an
id, a label, a prefilled form) goes through `useDialogStore`; list pages, dock tools, the command
palette and the admin page all raise the same request and get the same dialog, wording and
effects. `AppDialogs.tsx` lazy-loads each dialog/confirm by kind, and is the one place
`components/shell/` is allowed to import from `features/`.

**Persisted stores:** zustand `persist`, four keys — `pypsa-workspace` (open tabs and groups per
project, `workspace/store.ts`), `pypsa-workspace-layout` (recent projects, expanded workdir
directories, column widths), `pypsa-file-chooser` (last directory used), `pypsa-theme`. Raw
`lib/storage.ts` keys: `pypsa-dev-banner-dismissed`, `pypsa-version-cache`, and `pypsa-cols-*`
(one per table, suffixed by the caller's own storage key). There are no versions and no
migrations: a stored blob is parsed and what does not validate is dropped (`workspace/persistence.ts`),
and a rename just loses what a returning user had. Alpha users lose their open tabs and layout
once; the old `pypsa-editor-tabs` key is no longer read.

**Error surfacing:** mutations declare their own success toast and `onError: showApiError`
(`lib/api/queries/shared.ts`); a component calling a query hook never catches an `ApiError` or
picks an invalidation key itself.

**Lint gate:** `npm run lint` runs `oxlint --deny-warnings` — zero warnings tolerated.
`.oxlintrc.json`'s `no-restricted-imports` rule bans `@/features/*/**` (its message points at the
barrel); overrides exempt test files and the four files that legitimately
import deep feature paths (listed above).

**Fast Refresh:** component files export only components; constants/hooks/helpers live in
sibling `.ts` files (e.g. `ui/*-variants.ts`, `reports/use-report-doc.ts`, `workspace/section-context.ts`
vs `TabProvider.tsx`).

## Running Tests

**Requirements:** Python ≥ 3.13 + [uv](https://docs.astral.sh/uv/)

Install dev dependencies (first time only):

```bash
uv sync --extra dev --extra server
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

```bash
make test-stack-up
PYPSA_APP_TEST_REQUIRE_SANDBOX=1 make test-integration
make test-e2e
make test-stack-down
```

## License

The PyPSA App is licensed under the `AGPL-3.0` license.

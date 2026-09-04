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

The stack ships a local [Snakedispatch](https://github.com/PyPSA/snakedispatch) backend, so the
runs feature is enabled by default (`SNAKEDISPATCH_BACKENDS` in `compose/compose.yaml`).

### Local mode

Single-user, no Docker: one process on SQLite with auth off. Starting it is the whole CLI.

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
npx openapi-typescript ../../openapi.json -o src/lib/api/schema.d.ts
```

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

## License

The PyPSA App is licensed under the `AGPL-3.0` license.

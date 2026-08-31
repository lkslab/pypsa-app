# PyPSA App

> [!WARNING]
> This project is in early development. Expect frequent breaking changes and bugs.

Self-hosted web application for analyzing and visualizing PyPSA networks, with modular
architecture designed to extend into workflow execution, network editing, optimization,
and custom integrations.

## Running the App

Both modes serve the frontend from the host: run `npm run build` once (containerized mode) or
`npm run dev` (dev mode). See [Frontend](#frontend) below.

### Containerized mode (supported)

Runs the full backend stack in Docker (Postgres, Redis, Prefect server + worker, Snakedispatch,
and the Python API). This is the supported way to verify the app works end to end.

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

### Dev mode (for developer convenience)

Runs infrastructure services in Docker while the API runs on the host, enabling hot-reload
and faster iteration during development.

**Requirements:**
- Python ≥ 3.13 + [uv](https://docs.astral.sh/uv/)
- [Docker](https://docs.docker.com/get-docker/) with Compose

**1. Start Postgres, Redis, the Prefect server, and Snakedispatch**

```bash
docker compose -f compose/compose.services.yaml --env-file compose/.env.local up
```

**2. Run the backend API and the task worker**

The host-run API talks to the containerized Postgres, so it runs in server mode. Set
`MODE=server` in your local env (edit the untracked `.env` by hand):

```bash
MODE=server uv run --extra server --env-file compose/.env.local pypsa-app serve --reload
```

Background flows (statistics, plots, imports) execute in a separate worker. It runs on
the host too — a containerized worker would persist flow results under container paths
the host API cannot read back:

```bash
MODE=server uv run --extra server --env-file compose/.env.local python -m pypsa_app.worker
```

API docs available at [`http://localhost:8000/docs`](http://localhost:8000/docs).

Both modes ship a local [Snakedispatch](https://github.com/PyPSA/snakedispatch) backend on port
8010, so the runs feature is enabled by default (`SNAKEDISPATCH_BACKENDS` in `compose/.env.local`).

### Frontend

React + Vite SPA in `frontend/app/` (shadcn/ui, MapLibre, ECharts, TanStack Query).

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

**Regenerate API types** after backend schema changes (backend must be running):

```bash
npm run gen:api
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

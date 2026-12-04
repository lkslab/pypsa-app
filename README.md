# PyPSA App

> [!WARNING]
> This project is in early development. Expect frequent breaking changes and bugs.

Self-hosted web application for analyzing and visualizing PyPSA networks. It runs
workflows such as PyPSA-Eur on local or cluster compute. A built-in assistant helps with
analysis and runs.

## Running the App

**Local mode** needs no Docker, see [Local mode](#local-mode).

**Self-host** runs the published image with Postgres, Redis, a worker and the exec host. Edit
`compose/.env` (secrets, `EXEC_HOST_SECRET`, the runtime), then start it unchanged:

```bash
docker compose -f compose/compose.yaml up -d
```

On a KVM host add `-f compose/compose.microvm.yaml` to run workflows in microVMs. Pin a release
with `PYPSA_APP_TAG`. The API listens on `127.0.0.1:8000` (`APP_BIND`, `APP_PORT`); Postgres and
Redis publish no ports, so reach the database with
`docker compose -f compose/compose.yaml exec postgres psql -U pypsa_app pypsa_app`.

### Compute backends

`BACKENDS_FILE` points at a YAML file declaring the extra clusters a deployment can run workflows
on, alongside the `local` entry every stack gets for free. See [docs/backends.md](docs/backends.md)
for the field reference and a compose example.

### Local mode

Single-user, no Docker: one process on SQLite with auth off. Starting it is the whole CLI; API docs are at
[`http://localhost:8000/docs`](http://localhost:8000/docs).
From a source checkout, build the frontend once first with
`cd frontend/app && npm install && npm run build` (installs from a wheel ship it prebuilt).

```bash
uv run pypsa-app                 # serve at http://127.0.0.1:8000 and open a browser
uv run pypsa-app ~/my-study      # register a workflow checkout as a project, then serve
uv run pypsa-app ~/base.nc       # register a network file (.nc, .h5, .xlsx), then serve
uv run pypsa-app --no-browser --port 8080
uv run pypsa-app --info          # version, interpreter, and the data/database env vars
```

A registered directory is used in place, never copied (a run on a remote backend writes its
results back into it, never overwriting a newer local file); a registered network file is read where
it lies and converted into the app's own record, leaving the original untouched. Local mode
reads env vars or a `.env` file (`--data-dir` overrides `DATA_DIR`); the Mode column of
[docs/configuration.md](docs/configuration.md) lists which settings apply, and a server-only one is
refused. The data directory and database are private to your user (0700 and 0600).

Contributors working on the assistant or project context run `make local` instead: the same local
mode with reload and the vite dev server, no Docker. See
[docs/dev/development.md](docs/dev/development.md#developer-loop).

## Documentation

- [docs/assistant.md](docs/assistant.md): what the assistant does, model choice, tracing and configuration.
- [docs/authorization.md](docs/authorization.md): project roles and the access policy.
- [docs/backends.md](docs/backends.md): compute backends and `BACKENDS_FILE`.
- [docs/charts.md](docs/charts.md): the chart forms, the pill actions and what the assistant can adjust.
- [docs/configuration.md](docs/configuration.md): generated settings reference.
- [docs/glossary.md](docs/glossary.md): the store, bucket, site tier, snapshot, proposal and related terms.
- [docs/maps.md](docs/maps.md): the network map, the project Map tab, "Open on map" and the basemap.
- [docs/runs.md](docs/runs.md): runtimes, the KVM overlay, the pixi store, capacity, creating runs via the API.
- [docs/threat-model.md](docs/threat-model.md): the sandbox boundary and the `unsafe-process` fallback.
- [docs/workdirs.md](docs/workdirs.md): project directories and their git state.

## Contributing

See [AGENTS.md](AGENTS.md) for the rules, commands and the contributor docs.

## License

The PyPSA App is licensed under the `AGPL-3.0` license.

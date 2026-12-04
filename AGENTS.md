# AGENTS.md

dev-chain: forgejo lkstrp/pypsa-app

Issues/PRs live on `lkslab/pypsa-app`; pass `--repo lkslab/pypsa-app` to `gh`.

## Pinned trees, greenfield, versioning

- `workflows/pypsa-eur` (`LukasFrankenQ/pypsa-eur` soft fork, future forks land as
  `workflows/<model>`) is fetched by `make deps` from `pins.toml`, gitignored and excluded from
  ruff. The workflow profile's `pinned_ref` is its only pin. A fork change is a PR on the fork,
  then one PR here that bumps `pinned_ref` and re-anchors the cards.
- The knowledge cards live in `src/knowledge/base` and ship as package data.
- Greenfield while releases carry a prerelease suffix: no backwards compatibility, no data
  migrations, no deprecation paths, no compat shims. Delete, don't preserve. The `/api/v1` prefix
  stays (it carries HTTP API compatibility, not the app version), its contents break freely.
- Alembic stays squashed to one revision: regenerate with `make migration`, never append.
  `downgrade()` raises. After a regeneration recreate the database.
- Versioning is CalVer `YYYY.MINOR.MICRO` (MINOR the month, MICRO the same-month patch), e.g.
  `2026.9.0`. Pre-stable releases carry a PEP 440 prerelease suffix (`2026.9.0a1`, tagged
  `v2026.9.0-alpha`); tags are prefixed `v`. The first suffix-free tag marks stable and ends
  the greenfield policy.

Packaging and migration detail: [docs/dev/development.md](docs/dev/development.md).

## Commands

```bash
uv sync --extra dev --extra server      # the unit suite needs the server extra; microvm is KVM-only
uv run pytest                           # unit suite, serial
uv run pytest -n auto --dist loadgroup  # same across xdist workers, what CI and `make check` run
pre-commit run --all-files              # the single lint gate: ruff, codespell, gitleaks, lint-imports, ...
make dev            # full Docker stack at :8000, live: src/ bind-mounted with --reload, vite --watch
make check          # ruff + mypy + pytest + oxlint + checked frontend build; run before committing
make test-stack-up  # stack for the integration/e2e suites; test-integration, test-e2e, test-stack-down
make check-compose  # render every compose stack shape, Docker-only
uv run python scripts/preflight.py --data-dir <dir>  # read-only drift table before a usage test; --json for a harness
```

`make dev` stays live: backend edits reload; for frontend edits hard-refresh the browser
(watcher log in `.vite.log`).

Frontend (from `frontend/app/`): run `npm run lint` after any frontend edit and fix what it
reports; it includes the `@shadcn/lint` design-system gate, whose errors name the token to use.
Typecheck with `npx tsc -b` (bare `tsc --noEmit` fails on a pre-existing TS5101 config error).
Regenerate API types after route or schema changes, see [frontend/app/README.md](frontend/app/README.md). Test
fixtures typecheck against `schema.d.ts`: complete the fixture, never cast past the check.

## Deployment modes

- **local**: single-user, SQLite, auth off, the worker loop inside the api process, which also runs the assistant's turns. Non-local settings are rejected with "is a server-mode setting".
- **server**: multi-user Docker stack with PostgreSQL, Redis, auth and the services `api`, `worker` and `exec-host`
  around them.
- The `worker` runs workflow runs, tasks, assistant turns and report cell runs.
- `exec-host` runs jobs and tool calls (`EXEC_RUNTIME`), alone holds `/dev/kvm`, no DB or LLM
  credentials; the others call it with `EXEC_HOST_SECRET`. Local mode runs both in process.

Mode is resolved in `Settings` once. Code reads capability properties (`redis_enabled`,
`backends_editable`, `data_dir_confined`, `runs_enabled`, ...), never
`is_local`, outside `settings.py`, `boot.py` and `main.py`. `mode` may be read only to report it.
`tests/structure/test_mode_reads.py` enforces this.

## Placement rules

- New agent-facing services go in `services/agent/`; the agent itself lives in `backend/agent/`.
- A new agent need is a service that takes an `Access`, called from `backend/agent/calls.py`; no
  service acts without an `Access`.
- `src/recordstats` (standalone, like `runner`) owns read-side record opening, the SQL views over
  an opened record, the statistics vocabulary the agent imports and the read errors the backend maps
  to statuses (`RECORDSTATS_STATUS`). `backend/workdir/record.py` is the write-side door (conversion,
  stamps); nothing else imports datarecord (`record-doors`; ruff `TID251` bans
  `pypsa.network.io.datarecord` outside those two).
- `backend/workdir/` is the one package that names the project root, the containment guard and the
  app's on-disk layout (`.pypsa-app/`, `*.record/`, `networks/`). Others do I/O on the paths it
  returns and read the checkout's own files under a root they were handed, never joining into the
  layout or restating its names. The runner and the exec host build control dirs under their own
  `APP_DIR` contract. Two containment guards exist by design: the app's (`workdir.tree`) and the
  runner's. `tests/structure/test_layering.py` enforces it.
- A new model-facing tool must meet the typed-tool criterion in docs/dev/agent.md; otherwise it is skill
  text plus exec.
- Agent tools write project paths through the executor seam (`Executor.write_text`, or `stage` for
  a command's inputs), never with host Python, so under `microvm` the VM mount table stays the one
  write policy.
- Import direction is gated by `[tool.importlinter]` in `pyproject.toml` (the `lint-imports`
  hook); [docs/dev/architecture.md](docs/dev/architecture.md)'s "Import contracts" section renders every
  contract. `backend/agent` sits beside `api`, imports services and nothing below them
  (`agent-above-services`); wire types go in `backend/schemas/`. `src/knowledge` is the standalone reader of the knowledge tree (`Knowledge.open`, `Policy.open`) under `knowledge-standalone`, which reads the cards shipped in `src/knowledge/base`.

## Invariants

- **Replicas.** api replicas hold no per-process state; periodic work claims rows
  (`database.for_update_skip_locked`) or takes an advisory xact lock; rows owned in
  flight carry an owner instance id the reaper fails on a stale heartbeat. Only `TickHealth` stays
  per-process, by design: it feeds `/health`'s `reconcile` check.
- Every status change of an existing run row goes through `transition()` in
  `services/runs/status.py`.
- Work is a `jobs` row claimed by `jobs.claim_job`; lease writes belong to
  `backend/jobs.py`.
- A worker polls the jobs table every second; the enqueue nudge in `backend/jobs_nudge.py` only
  shortens the wait, the poll stays the source of truth.
- A claimed QUEUED run is alive; only the run job's own launch promotes it to RUNNING.
- Registered project directories are guest dirs: never mutate their git state
  ([docs/workdirs.md](docs/workdirs.md)).

## Tests

- Plain `pytest` skips the `integration`, `eval`, `scale` and `benchmark` markers; `-m` re-selects one.
- `tools/testbench` (simulated-user evals plus an OTLP trace console) is its own uv project
  that drives the app over HTTP only and never imports `pypsa_app`. Run its gates from inside
  it (README there). A route or schema change updates its client in the same PR.
- Parametrize ids are deterministic (no `uuid4()`); tests sharing an external resource carry the
  same `pytest.mark.xdist_group`.
- `BOOTSTRAP_USER` (`tests/integration/conftest.py`) and `E2E_USER` (`e2e/helpers/api.ts`) hold
  identical credentials.
- Both stack suites stay re-runnable against a never-reset stack: unique names, no assertions on
  list length or emptiness. The integration suite is strictly black-box: HTTP only, no app
  imports, no DB access.
- Shared helpers live in `tests/helpers/`; extend those instead of per-file helpers.

Suites, markers, CI shapes and the fixture workflow: [docs/dev/testing.md](docs/dev/testing.md).

## Code style

- Python ≥3.13; relative imports are banned (ruff).
- Commits follow conventional commits (`fix:`, `feat:`, `refactor(backend):`).
- Routes are thin adapters over services; queries, commits and refusals belong to a service.
  A route returns what one service call returns and never names a schema at runtime. The
  `route-thinness` hook (rules `sqlalchemy-import`, `session-call`, `schema-call`,
  `response-model`) and the `routes-stay-thin` import contract enforce it, and routes never
  import other route modules.
- Raise a kind from `backend/errors.py` with a sentence at the call site; subclass a kind only to
  set `code` or add body fields through `extras()`. `fastapi.HTTPException` lives only in
  `api/error_handlers.py` (ruff `TID251`; exemptions in `pyproject.toml`). `DomainError.detail` is
  client-facing: name the artifact or the rule, never a filesystem path.
- `except Exception` logs at WARNING+ with `exc_info=True` and the subject id, or records the
  failure in the result the caller reads. Every `# noqa: BLE001` carries a trailing reason.
- Every subprocess goes through `backend/process/command.py` (`run_command`, `run_git`).
- Request, run and task ids come from the `observability/correlation.py` contextvars and are never passed in `extra`; a log line names its subject via `extra` only when that subject is not the bound context.
- `backend/services/access/policy.py` is the only place a project role is computed: 404 with no role, 403 when the
  role ranks too low ([docs/authorization.md](docs/authorization.md)).
- mypy strict and coverage span `src/pypsa_app`, `src/runner`, `src/recordstats`, `src/knowledge`.
- Frontend: one feature domain per `src/features/<domain>/` with a curated `index.ts` barrel;
  cross-feature imports go through the barrel, enforced by oxlint `no-restricted-imports`. The
  README's Frontend section has the full layout.

Full prose for each rule: [docs/dev/development.md](docs/dev/development.md).

## Gotchas

- API calls (`curl`, scripts) need `Accept: application/json`, otherwise the SPA catch-all serves
  HTML ([docs/runs.md](docs/runs.md)).
- Assistant instruction text is markdown under `src/pypsa_app/backend/agent/context/`, not Python strings
  ([docs/dev/agent.md](docs/dev/agent.md)).
- After editing `settings.py`, regenerate `compose/.env.example` and `docs/configuration.md` with
  `tools/generate_settings_docs.py`.

## Where things are documented

- [docs/dev/architecture.md](docs/dev/architecture.md): one line per module and feature domain, plus the
  import contracts; generated by the `generate-architecture-docs` hook,
  which fails when the regeneration changes the file.
- [docs/authorization.md](docs/authorization.md): project roles and admin permissions.
- [docs/threat-model.md](docs/threat-model.md): the sandbox boundary, the worker's trust, the
  write funnel.
- [docs/backends.md](docs/backends.md): compute backends and `backends.yaml`.
- [docs/runs.md](docs/runs.md): runtimes, the KVM overlay, pixi cache, run concurrency, execution
  flow, creating runs via the API.
- [docs/dev/agent.md](docs/dev/agent.md): instruction tree, knowledge base, agent turns.
- [docs/workdirs.md](docs/workdirs.md): the project workdir contract.
- [docs/dev/runs.md](docs/dev/runs.md): run mechanics behind the operator page.
- [docs/dev/charts.md](docs/dev/charts.md): how a chart gets from a definition to pixels.
- [frontend/DESIGN.md](frontend/DESIGN.md): rules for anyone touching `frontend/`.
- [docs/dev/testing.md](docs/dev/testing.md): suites, markers, CI shapes.
- [docs/dev/development.md](docs/dev/development.md): packaging, migrations, config, previews, frontend
  gates, code-style prose.

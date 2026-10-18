# AGENTS.md

dev-chain: forgejo lkstrp/pypsa-app

Issues/PRs live on `lkslab/pypsa-app`; pass `--repo lkslab/pypsa-app` to `gh`.

## Submodules, greenfield, versioning

- Three submodules, initialised non-recursively (`git submodule update --init`):
  `workflows/pypsa-eur` (`lkslab/pypsa-eur` soft fork; future forks land as `workflows/<model>`),
  `src/pypsa_app/knowledge` (`lkslab/zygon-knowledge`, the assistant's knowledge base), `dev`
  (`lkslab/pypsa-app-dev`, evals). Ruff and pytest exclude all three.
- Change one by committing inside it, then commit the pointer bump here in the same step. Push the
  submodule to a branch named like the pypsa-app branch before the PR.
- Greenfield while releases carry a prerelease suffix: no backwards compatibility, no data
  migrations, no deprecation paths, no compat shims. Delete, don't preserve. The `/api/v1` prefix
  stays (it carries HTTP API compatibility, not the app version), its contents break freely.
- Alembic stays squashed to one revision: regenerate with `make migration`, never append.
  `downgrade()` raises. After a regeneration recreate the database.
- Versioning is CalVer `YYYY.MINOR.MICRO` (MINOR the month, MICRO the same-month patch), e.g.
  `2026.9.0`. Pre-stable releases carry a PEP 440 prerelease suffix (`2026.9.0a1`, tagged
  `v2026.9.0-alpha`); tags are prefixed `v`. The first suffix-free tag marks stable and ends
  the greenfield policy.

Packaging and migration detail: [docs/development.md](docs/development.md).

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
make scenarios      # serve every recorded scenario (scenarios/) from a fresh data dir
```

`make dev` stays live: backend edits reload; for frontend edits hard-refresh the browser
(watcher log in `.vite.log`).

Frontend (from `frontend/app/`): run `npm run lint` after any frontend edit and fix what it
reports; it includes the `@shadcn/lint` design-system gate, whose errors name the token to use.
Typecheck with `npx tsc -b` (bare `tsc --noEmit` fails on a pre-existing TS5101 config error).
Regenerate API types after route or schema changes, see the README's Frontend section. Test
fixtures typecheck against `schema.d.ts`: complete the fixture, never cast past the check.

## Deployment modes

- **local**: single-user, SQLite, auth off, ephemeral Prefect; the assistant runs as a subprocess
  the backend supervises. Non-local settings are rejected with "is a server-mode setting".
- **server**: multi-user Docker stack with PostgreSQL, Redis, a Prefect server + worker, and auth.

Mode is resolved in `Settings` once. Code reads capability properties (`redis_enabled`,
`prefect_embedded`, `backends_editable`, `data_dir_confined`, `agent_enabled`, ...), never
`is_local`, outside `settings.py`, `boot.py` and `main.py`. `mode` may be read only to report it.
`scripts/check_mode_reads.py` enforces this.

## Placement rules

- New agent-facing services go in `services/agent/`.
- A new agent need goes on the public API as a route marked `SCOPED_CREDENTIAL_ROUTE`
  (`backend/auth/credentials.py`). A private module under `routes/agent/backchannel/` needs a row in
  the [docs/threat-model.md](docs/threat-model.md) inventory; `tests/test_backchannel_inventory.py`
  enforces it.
- `src/recordstats` (standalone, like `runner`) owns read-side record opening, the SQL views over
  an opened record, the statistics vocabulary the agent imports and the read errors the backend maps
  to statuses (`RECORDSTATS_STATUS`). `backend/kernel/record.py` is the write-side door (conversion,
  stamps); nothing else imports datarecord (`record-doors`; ruff `TID251` bans
  `pypsa.network.io.datarecord` outside those two).
- `backend/kernel/workdir.py` is the only module that touches workdir paths.
- A new model-facing tool must meet the typed-tool criterion in docs/agent.md; otherwise it is skill
  text plus exec.
- Agent tools write project paths through the executor seam (`Executor.write_text`, or `stage` for
  a command's inputs), never with host Python, so under `microvm` the VM mount table stays the one
  write policy.
- Import direction is gated by `[tool.importlinter]` in `pyproject.toml` (the `lint-imports`
  hook); [docs/architecture.md](docs/architecture.md)'s "Import contracts" section renders every
  contract. `backend` never imports `agent`; shared types go in `src/agent_contract`. On dev the
  contract carries sanctioned ignores for the Context tab (`knowledge_docs`), the sessions route's
  tool specs and the session service's study-type check, which read the agent package in-process
  by design — to settle before those features move to main.

## Invariants

- **Replicas.** api replicas hold no per-process state; periodic work claims rows
  (`claims.claim`/`claim_due`) or takes an advisory xact lock; rows owned in
  flight carry an owner instance id the reaper fails on a stale heartbeat. Only `TickHealth` stays
  per-process, by design: it feeds `/health`'s `reconcile` check. The agent is
  the one stateful tier.
- Every status change of an existing run row goes through `transition()` in
  `services/runs/status.py`.
- Concurrency slots are explicit leases in `services/runs/limits.py`, never Prefect's
  `concurrency()` context manager.
- A fresh-heartbeat QUEUED run row is alive; only the flow's own launch step promotes it to RUNNING.
- Registered project directories are guest dirs: never mutate their git state
  ([docs/workdirs.md](docs/workdirs.md)).

## Tests

- Plain `pytest` skips the `integration`, `eval`, `scale` and `benchmark` markers; `-m` re-selects one.
- Tests that submit or execute Prefect flows carry `pytest.mark.prefect`.
- Parametrize ids are deterministic (no `uuid4()`); tests sharing an external resource carry the
  same `pytest.mark.xdist_group`.
- `BOOTSTRAP_USER` (`tests/integration/conftest.py`) and `E2E_USER` (`e2e/helpers/api.ts`) hold
  identical credentials.
- Both stack suites stay re-runnable against a never-reset stack: unique names, no assertions on
  list length or emptiness. The integration suite is strictly black-box: HTTP only, no app
  imports, no DB access.
- Shared helpers live in `tests/helpers/`; extend those instead of per-file helpers.

Suites, markers, CI shapes and the fixture workflow: [docs/testing.md](docs/testing.md).

## Code style

- Python ≥3.13; relative imports are banned (ruff).
- Commits follow conventional commits (`fix:`, `feat:`, `refactor(backend):`).
- Routes are thin adapters over services; queries, commits and refusals belong to a service.
  A route returns what one service call returns and never names a schema at runtime. The
  `route-thinness` hook (rules `sqlalchemy-import`, `session-call`, `schema-call`,
  `response-model`) and the `routes-stay-thin` import contract enforce it, and routes never
  import other route modules.
- Services, tasks, filters and utils raise `DomainError` subclasses, never `fastapi.HTTPException`
  (ruff `TID251`; exemptions in `pyproject.toml`). `DomainError.detail` is client-facing: name the
  artifact or the rule, never a filesystem path.
- `except Exception` logs at WARNING+ with `exc_info=True` and the subject id, or records the
  failure in the result the caller reads. Every `# noqa: BLE001` carries a trailing reason.
- Every subprocess goes through `backend/process/command.py` (`run_command`, `run_git`).
- Request, run and task ids come from the `observability/correlation.py` contextvars and are never passed in `extra`; a log line names its subject via `extra` only when that subject is not the bound context.
- `backend/policy.py` is the only place a project role is computed: 404 with no role, 403 when the
  role ranks too low ([docs/authorization.md](docs/authorization.md)).
- mypy strict and coverage span `src/pypsa_app`, `src/agent`, `src/runner`.
- Frontend: one feature domain per `src/features/<domain>/` with a curated `index.ts` barrel;
  cross-feature imports go through the barrel, enforced by oxlint `no-restricted-imports`. The
  README's Frontend section has the full layout.

Full prose for each rule: [docs/development.md](docs/development.md).

## Gotchas

- API calls (`curl`, scripts) need `Accept: application/json`, otherwise the SPA catch-all serves
  HTML ([docs/runs.md](docs/runs.md)).
- Assistant instruction text is markdown under `src/agent/context/`, not Python strings
  ([docs/agent.md](docs/agent.md)).
- After editing `settings.py`, regenerate `compose/.env.example` and `docs/configuration.md` with
  `scripts/generate_settings_docs.py`.

## Where things are documented

- [docs/architecture.md](docs/architecture.md): one line per module and feature domain, plus the
  import contracts; generated by the `generate-architecture-docs` hook,
  which fails when the regeneration changes the file.
- [docs/authorization.md](docs/authorization.md): project roles and admin permissions.
- [docs/threat-model.md](docs/threat-model.md): the agent's credential, sandbox boundary,
  backchannel inventory.
- [docs/backends.md](docs/backends.md): compute backends and `backends.yaml`.
- [docs/runs.md](docs/runs.md): runtimes, the KVM overlay, pixi cache, run concurrency, execution
  flow, creating runs via the API.
- [docs/agent.md](docs/agent.md): instruction tree, knowledge base, agent turns.
- [docs/workdirs.md](docs/workdirs.md): the project workdir contract.
- [docs/testing.md](docs/testing.md): suites, markers, CI shapes.
- [docs/development.md](docs/development.md): packaging, migrations, config, previews, frontend
  gates, code-style prose.

# Development

Recipes: the developer loop, packaging, migrations, configuration, the frontend gates.

## Developer loop

`make local` is the loop for assistant and context work. It runs the app in local mode with
`--reload` on SQLite, plus the vite dev server, with no Docker. Open
[`http://localhost:5173`](http://localhost:5173), where vite proxies `/api` to the app on
`127.0.0.1:8000`. Backend edits under `src` restart the app and frontend edits hot-reload. Ctrl-C
stops both.

State lives in the gitignored `.local-data/` (`LOCAL_DATA_DIR=<dir> make local` picks another one),
apart from the compose stack's `data/`. Delete the directory to start from an empty database. The
env surface is the settings whose Mode column in [configuration.md](../configuration.md) reads
`both` or `local`, read from the environment or the root `.env`.

`make dev` is the compose stack (Postgres, Redis, worker, exec host) for server-mode work.

## Pinned trees and packaging

One tree is fetched into the checkout rather than committed, and it is gitignored:
`workflows/pypsa-eur` is the `LukasFrankenQ/pypsa-eur` soft fork (future forks land as
`workflows/<model>`). `pins.toml` lists it. Its entry names the pypsa-eur workflow profile,
whose `repo_url` and `pinned_ref` stay the fork's only pin.

`make deps` (`scripts/fetch_pins.py`) fetches each pin shallowly over https and checks it out
detached at its sha. A path already at its sha is left alone, and a path with local changes is
refused. `--only <path>` limits the run to one tree, and `--reference <path>=<dir>` borrows the
objects of a local clone that already has the sha, so nothing goes over the network.

A change to the fork is its own PR on the fork, followed by one PR here that bumps `pinned_ref`
and edits `pinned_ref` in the model's `model.yaml`. The knowledge registry lives in
`src/knowledge/base` and the wheel and the image carry it as package data; the policy tables come from the `policy` extra.

## Migrations

The database left greenfield at #876. Alembic keeps a revision chain rooted at `0086`, and
`make migration m="add foo"` appends a revision from the ORM diff with the next sequential id,
rendering boolean server defaults portably as `sa.false()`. Never squash, regenerate or delete a
revision.

- A model change ships with its revision.
- A destructive change (a table drop, a column moved or dissolved, a type change that loses values)
  carries its data migration in the same revision file. The tool marks each such op with
  `# DATA MIGRATION REQUIRED`.
- `downgrade()` is real where the change is reversible, and says so where a data migration cannot be
  reversed.
- Revisions render in batch mode, so one revision runs as a table copy on SQLite and as `ALTER` on
  Postgres.

Boot upgrades a database stamped anywhere on the chain to head, then refuses when the live schema
diverges from the ORM metadata. A database stamped before the root, or with a revision the code does
not know, still refuses to boot and has to be recreated. The rest of the app (HTTP API, settings,
CLI, on-disk layout) stays greenfield until the first stable tag.

## Configuration

- `compose/backends.yaml`: the compose stack's compute backends; see [backends.md](../backends.md).
- Tests build settings with `settings_override(**overrides)` from `tests/support/settings.py`,
  the one way to get a validated, installed `Settings`. Attribute patches
  (`monkeypatch.setattr(settings, ...)`) are held to the patch allowlist in
  `tests/structure/test_patch_allowlist.py`: no new in-tree target outside its `BOUNDARY` stubs.
- Local mode's env surface is the settings whose Mode column in `docs/configuration.md` is `both` or
  `local`, generated from `FIELD_SCOPES`; any other setting is refused with "`NAME` is a
  `<scope>`-mode setting and MODE=`local`".

A project binds one registry model, `Project.model_id`, chosen at creation (`ProjectCreate.model`:
absent binds `settings.default_model`, null binds none) or by the first clone request, whose `workflow`
field takes a registry id or a raw URL (a raw URL binds none). `GET /api/v1/models` and
`GET /api/v1/models/{id}` list the registered models with card metadata and derived counts
(`schemas/models.py::ModelSummary`), and the frontend's `useModels()` feeds the projects page select.
`DEFAULT_MODEL` is validated against the registry at boot.

Workflow profiles load from the knowledge registry: the `workflow` block of
`src/knowledge/base/models/<id>/model.yaml` holds the repo pin and retrieved inputs plus the
result-path templates and specs rules (the key list, the `sectors` vocabulary and the `config_paths`
from a spec key to its config key). Adding a model is a new `models/<id>/` directory with a
`model.yaml`, then `uv run python -m knowledge.schema` to regenerate the schemas; a model card needs
its general twin. Re-anchoring after a fork bump is one line, `workflow.pinned_ref`. A workflow
without a manifest runs with generic bundle checks.

## Usage-test preflight

Run `uv run python scripts/preflight.py` before a usage test. It only reads, never fixes, and
prints one table of `ok`, `warn` and `block` rows with the fix next to each failing one. It exits
1 when anything blocks; `--json` prints the same rows for a harness.

- `repo`, always: the fork checkout, the knowledge registry and its pin, the Python env and
  frontend bundle, the working tree and `.env`.
- `instance`, with `--data-dir <dir>` or `--launch <name>` (an entry of the gitignored
  `.claude/launch.json`): the Alembic revision, the LLM provider, `backends.yaml`, leftover
  snakemake locks, and a local-mode instance already on the port.

The fork checkout row compares `workflows/pypsa-eur` with the manifest's `pinned_ref`, and blocks
when the manifest has no pin. `tests/knowledge/test_preflight_real_tree.py` enforces the same rule
in CI against the shipped registry, while the preflight honours `KNOWLEDGE_DIR`.

## Frontend gates

**Design lint.** The design system is enforced by `@shadcn/lint`, an AST-based gate folded into
`npm run lint` (`oxlint --deny-warnings`, run by `make lint`). Its rules and contracts live in
`frontend/app/.oxlintrc.json`, and the local `design/banned-classes` rule
(`frontend/app/lint/banned-classes.ts`) keeps the typographic opinions it cannot express, with
overrides in the same file. Its errors name the offending class and the token or variant to use
instead. Fixtures under `frontend/app/design-lint-fixtures/` lock the config via
`src/test/structure/lint-config.test.ts` (in `make test-frontend`). The gate runs through
oxlint's JS-plugin host; a dedicated `@shadcn/lint`-under-ESLint pass is the documented fallback
if that host ever stops honouring `settings.shadcn`/`contracts`. The same file's `no-restricted-imports` rule enforces the
barrel rule (curated named re-exports, no `export *`; intra-feature imports stay relative; dynamic
`import()` keeps deep paths for code splitting), with overrides for tests and the files that
legitimately lazy-import deep feature paths.

**API types.** Regenerate after backend route or schema changes with `uv run --no-sync pre-commit run dump-openapi --all-files; uv run --no-sync pre-commit run generate-schema-types --all-files`, both enforced by pre-commit. `tools/dump_openapi.py` merges server and local mode into repo-root
`openapi.json` (auth, feedback and admin mount when `auth_enabled`, OIDC when `auth_enabled` and
`oidc_enabled`, `projects.local_router` when `is_local`, runs when `runs_enabled`, the agent and settings always); the `generate-schema-types` hook then regenerates `schema.d.ts` from it.

**Typecheck.** Use `npx tsc -b`: a bare `tsc --noEmit` fails on the TS5101 deprecation of `baseUrl` in
the root `tsconfig.json`, which also has `"files": []` and so checks nothing.

**Typed fixtures.** Frontend test fixtures typecheck against `schema.d.ts`: the harness's `route`
(`src/test/query-harness.tsx`) checks two-arg bodies against the matched path's response schema,
so a schema change can surface fixture errors in `tsc -b`. Complete the fixtures (shared bases:
`VERSION`, `ME`, `RUN`, `LIST_META`); an explicit status or function body opts out.

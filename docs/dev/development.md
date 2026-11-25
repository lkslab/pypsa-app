# Development

Recipes: packaging, migrations, configuration, the frontend gates.

## Pinned trees and packaging

Two trees are fetched into the checkout rather than committed, and both are gitignored:
`workflows/pypsa-eur` is the `LukasFrankenQ/pypsa-eur` soft fork (future forks land as
`workflows/<model>`), and `src/pypsa_app/knowledge` is `lkslab/zygon-knowledge`. `pins.toml`
lists them. The knowledge entry carries its own `url` and `sha`. The fork entry names the
pypsa-eur workflow profile, whose `repo_url` and `pinned_ref` stay the fork's only pin.

`make deps` (`scripts/fetch_pins.py`) fetches each pin shallowly over https and checks it out
detached at its sha. A path already at its sha is left alone, and a path with local changes is
refused. `--only <path>` limits the run to one tree (`make knowledge` is the knowledge-only
alias `make dev` uses), and `--reference <path>=<dir>` borrows the objects of a local clone that
already has the sha, so nothing goes over the network. `GH_TOKEN`, when set, authenticates the
private knowledge repo.

A change to the fork is its own PR on the fork, followed by a `pinned_ref` bump here. Before a
knowledge `sha` bump, the new tree passes its own validator (from `src/pypsa_app/knowledge`,
`uv run --no-project --python 3.13 --with pyyaml --with pydantic python tools/validate.py`)
and the `knowledge`-marked tests here (`REQUIRE_KNOWLEDGE_TESTS=1 uv run pytest -m knowledge`),
the gate CI enforces. The image and
the wheel carry only the knowledge tree.

## Migrations

Alembic stays squashed to a single revision. `make migration` deletes the old revision,
autogenerates a fresh one with the next sequential id, and renders boolean server defaults portably
as `sa.false()`. The app refuses to boot when the live schema diverges from the ORM metadata or
carries a revision the code does not know, so after a regeneration recreate the database (the
bumped id makes an old one refuse to boot). Staging data is disposable.

## Configuration

- `compose/backends.yaml`: the compose stack's compute backends; see [backends.md](../backends.md).
- Tests build settings with `settings_override(**overrides)` from `tests/support/settings.py`,
  the one way to get a validated, installed `Settings`. Attribute patches
  (`monkeypatch.setattr(settings, ...)`) are held to the patch allowlist in
  `tests/structure/test_patch_allowlist.py`: no new in-tree target outside its `BOUNDARY` stubs.
- Local mode's env surface is `MODE` + `DATA_DIR` + `PIXI_PATH` + `KNOWLEDGE_DIR` plus the
  both-mode `worker` knobs (the Worker settings: `WORKER_KINDS`, `WORKER_RUNS`,
  `WORKER_TASKS`, `WORKER_TURNS`, `WORKER_CELL_RUNS`); every other setting is server-only and rejected with "is a server-mode setting".

Workflow profiles live as `backend/workflows/profiles/<id>.yaml`, one file per model: the repo pin
and retrieved inputs plus the result-path templates and specs rules (the key list, the `sectors` vocabulary and the
`config_paths` from a spec key to its config key). Adding a profiled model is a
new YAML file; a workflow without one runs with generic bundle checks.

## Usage-test preflight

Run `uv run python scripts/preflight.py` before a usage test. It only reads, never fixes, and
prints one table of `ok`, `warn` and `block` rows with the fix next to each failing one. It exits
1 when anything blocks; `--json` prints the same rows for a harness.

- `repo`, always: the fork checkout, the knowledge tree and its anchors, the Python env and
  frontend bundle, the working tree and `.env`.
- `instance`, with `--data-dir <dir>` or `--launch <name>` (an entry of the gitignored
  `.claude/launch.json`): the Alembic revision, the LLM provider, `backends.yaml`, leftover
  snakemake locks, and a local-mode instance already on the port.

The knowledge anchor row applies the pin rule that
`tests/knowledge/test_preflight_real_tree.py` enforces in CI: the profile's `pinned_ref` and
every pypsa-eur topic, carrier and method card's `version_anchor.ref` (read through
`Knowledge.anchors()`) name one commit. A fork bump therefore ships with the knowledge re-anchor
(the recipe in the knowledge tree's `CLAUDE.md`). The test reads the fetched knowledge tree while
the preflight honours `KNOWLEDGE_DIR`. The fork checkout row compares `workflows/pypsa-eur` with
`pinned_ref`, and the knowledge tree row compares the tree with its `pins.toml` sha.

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

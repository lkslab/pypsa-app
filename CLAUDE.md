# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

dev-chain: forgejo lkstrp/pypsa-app

GitHub issues/PRs currently live on `lkslab/pypsa-app`, not `PyPSA/pypsa-app`. Use `--repo lkslab/pypsa-app` for all `gh` operations.

Submodules, initialised non-recursively (`git submodule update --init`): `workflows/pypsa-eur`
is the `lkslab/pypsa-eur` soft fork (future forks land as `workflows/<model>`),
`src/pypsa_app/knowledge` is `lkslab/zygon-knowledge`, the assistant's knowledge base, shipped
as package data so the gitlink is its only pin, `dev` is `lkslab/pypsa-app-dev` (evals). Work inside one like any
directory: commit there, then commit the pointer bump here in the same step, and push the
submodule to a branch named like the pypsa-app branch before the PR (the headless harness does
that itself). The submodule repos' `main` is caught up by hand. Ruff excludes the three dirs and
pytest never touches them; the image and the wheel build carry only the knowledge one.

Greenfield policy: while releases carry a prerelease suffix (see Versioning below) there is no backwards compatibility. No data migrations, no deprecation paths, no compat shims. Delete, don't preserve. Staging data is disposable. Alembic stays squashed to a single revision: regenerate it with `make migration` (which deletes the old revision, autogenerates a fresh one with the next sequential id, and renders boolean server defaults portably as `sa.false()`), never append. `downgrade()` raises. The app refuses to boot when the live schema diverges from the ORM metadata or carries a revision the code does not know, so after a regeneration recreate the database (the bumped id makes an old one refuse to boot). The `/api/v1` prefix stays, but its contents break freely. Ends at the first suffix-free (stable) release.

Versioning: CalVer, `YYYY.MINOR.MICRO` (MINOR is the month, MICRO the same-month patch), e.g. `2026.9.0`. Pre-stable releases carry a PEP 440 prerelease suffix (`2026.9.0a1`, tagged `v2026.9.0-alpha`); the first suffix-free tag marks stable and there is no suffix after it. The `/api/v1` prefix carries HTTP API compatibility, not the app version. Tags are prefixed `v`.

## Common Commands

### Python/Backend
```bash
uv sync --extra dev --extra server  # Install all extras (the unit suite needs the server extra installed to pass; the microvm extra, microsandbox, is KVM-only and never required locally)
uv run pypsa-app --reload            # Run dev server in local mode (API at :8000, opens a browser)
uv run pypsa-app ~/my-study          # Same, registering a directory (project) or network file (.nc/.h5/.xlsx) first
uv run pypsa-app --no-browser        # Same without the browser; --info prints the installation info
uv run pypsa-app --scenario all      # Serve every recorded scenario (scenarios/) from a fresh data dir; `make scenarios`
python -m pypsa_app.scenarios record <project> <name>   # Freeze a running instance's project as a scenario
uv run pytest                        # Run tests
uv run pytest -n auto --dist loadgroup  # Same, across xdist workers (what CI and `make check` run)
uv run pytest tests/test_foo.py::test_bar  # Run single test
uv run ruff check src/               # Lint Python
uv run ruff format src/              # Format Python
```

Migration tests also run against Postgres when `TEST_POSTGRES_URL` is set, and the turn-log contract test against Redis when `TEST_REDIS_URL` is set.

### Frontend (from `frontend/app/`)
```bash
npm install          # Install dependencies
npm run dev          # Dev server at :5173 (proxies /api to :8000)
npm run build        # Checked build: tsc + vitest + vite (output to src/pypsa_app/backend/static/app)
npm run test         # vitest only
npm run lint         # oxlint, incl. the @shadcn/lint design-system gate
npx tsc -b           # typecheck (bare `tsc --noEmit` fails on a pre-existing TS5101 config error)
```

The design system is enforced by `@shadcn/lint`, an AST-based gate folded into
`npm run lint` (its rules and contracts live in `.oxlintrc.json`, and `scripts/design-lint.sh`
keeps only the typographic opinions it cannot express). Its errors name the offending
class and the token or variant to use instead, so **run `npm run lint` after any frontend
edit and fix what it reports** rather than waiting for CI. Fixtures under
`design-lint-fixtures/` lock the config via `scripts/design-lint-config.sh` (in `make check`).
The gate runs through oxlint's JS-plugin host; a dedicated `@shadcn/lint`-under-ESLint pass
is the documented fallback if that host ever stops honouring `settings.shadcn`/`contracts`.

Regenerate API types after backend route/schema changes:
`uv run python scripts/dump_openapi.py` (merges server + local mode into repo-root `openapi.json`), then from `frontend/app/`:
`npx --package typescript@5.9.3 --package openapi-typescript@7.13.0 openapi-typescript ../../openapi.json -o src/lib/api/schema.d.ts`
(the repo's pinned typescript 7 native preview breaks a bare `npx openapi-typescript`).
Frontend test fixtures typecheck against `schema.d.ts`: the harness's `route`
(`src/test/query-harness.tsx`) checks two-arg bodies against the matched path's
response schema, so a schema change can surface fixture errors in `tsc -b` —
complete the fixtures (shared bases: `VERSION`, `ME`, `RUN`, `LIST_META`), never
cast past the check; an explicit status or function body opts out.

### Pre-commit (ruff, codespell, gitleaks, actionlint, etc.)

The single lint gate, in both `make check` and CI's Pre-commit + Mypy job — no separate ruff step.
```bash
pre-commit run --all-files
```
`lint-imports` runs the import-linter contracts declared in `pyproject.toml`'s `[tool.importlinter]`.
`generate-architecture-docs` regenerates `docs/architecture.md` and fails the hook if that changes anything, keeping it fresh.

### Run the full stack (Docker)
```bash
make dev     # start everything (API :8000 + postgres/redis/prefect), wait until it answers
make down    # stop the stack and the frontend watcher
make logs    # tail .compose.log
make check   # every check: ruff + mypy + pytest + oxlint + checked frontend build; run before committing

make test-stack-up     # boot the stack the integration/e2e suites run against
make test-integration  # black-box HTTP suite against that stack
make test-e2e          # Playwright browser journeys against that stack
make test-stack-down   # tear it down (-v, so the next boot starts empty)

make check-compose  # render every compose stack shape (dev/test/isolated/microvm/preview), Docker-only, not part of `make check`

make guest-image  # build the one microVM guest image: data/guest-image/guest.tar
bash scripts/build_guest_image.sh  # same tarball, what tests/runner/test_transport_microvm_kvm.py boots
```

`make dev` is live: the `api` container bind-mounts `src/` and runs with `--reload`, and a
`vite build --watch` runs in the background (`.vite.log`). Edit backend Python and it reloads; edit frontend
and hard-refresh the browser. No need to re-run `make dev` after a change. App at http://localhost:8000.

Raw compose (what the Makefile wraps): `docker compose -f compose/compose.yaml --env-file compose/.env.local up --build`.

`AGENT_EXEC_RUNTIME` (`compose/.env.local`) is one line feeding two containers: the `api` and the
`agent` both read it, and the app refuses to boot on a mismatch with the agent's own report. It
defaults to `unsafe-process` (tool calls run unconfined). `RUN_RUNTIME` is the same shape for
runs, one line feeding the `api` and `prefect-worker` containers so the api's own `/health` reflects
the worker's resolved runtime; `Settings` itself defaults it to `disabled` (fail-safe, mirroring
`AGENT_EXEC_RUNTIME`), but `compose/.env.local` sets it to `unsafe-process` for the dev and test
stacks, explicit on the preview overlay instead. The `agent` container's `data/projects` mount
carries every network record too, since a record is a directory inside its project's workdir, at the
same absolute path `ProjectNetworkInfo.record_path` stores; under the `microvm` runtime every exec tool call
and the figure-script runner binds those records read-only (the mount table is the write policy), so they read a
project's networks without writing to them; `unsafe-process` runs unconfined as ever.
`compose/compose.microvm.yaml` is an opt-in overlay switching both to `microvm`,
picked up only on a host with `/dev/kvm`: the Makefile probes
`KVM_GID := $(shell test -e /dev/kvm && stat -c %g /dev/kvm)` (GNU `stat`; empty, hence no overlay,
on any host without the device — including a Mac, where `stat -c` isn't even the right flag) and
adds `-f compose/compose.microvm.yaml` to `COMPOSE`/`COMPOSE_TEST`/`COMPOSE_ISO` whenever it is
non-empty. The probe only runs when nothing already set `KVM_GID`, so an env var or a command-line
override always wins — `KVM_GID= make dev` forces the base stack even on a KVM host. On a host
where the overlay is in play, `make dev`, `make test-stack-up` and `make test-stack-up-isolated`
also depend on `make guest-image`, which shells out to the build script's own `--check` first
so a tarball that already reflects the current Dockerfile and pinned tool lock isn't rebuilt on
every invocation. The overlay gives the `agent` and `prefect-worker` containers `/dev/kvm`
and `KVM_GID`; `entrypoint.sh` adds `appuser` to a group sharing that gid (creating one if the
host's doesn't already exist in the container) before dropping to it via `gosu`, so the microvm
runtime opens the device without the container running as root or gaining capabilities. It refuses
to boot instead if `KVM_GID=0` (the device is owned by the root group on the host) rather than put
appuser in root.

Both `microvm` runtimes need a warm pixi cache: one setting, `VM_PIXI_CACHE_DIR`
(`runner.settings.VmSettings`, and the optional `VM_DOWNLOAD_CACHE_DIR`), points every
container — api, prefect-worker and agent alike — at the same host-side
`data/runner/pixi-cache` bind mount, and a cold cache measured 48x slower installing a
workflow's conda env than a warm one in the spike this replaced. Warm it once with
`docker compose exec prefect-worker pixi install --manifest-path <workdir>/pyproject.toml`, or by
running a workflow once under `RUN_RUNTIME=unsafe-process` first. microsandbox itself keeps no
state outside the spawner container (`/home/appuser/.microsandbox`), so restarting `agent` ends
every tool-call VM it held and restarting `prefect-worker` (the spawner for runs now) ends every
run VM it held; the tick loop (`run_sync_interval`) is what notices and marks those runs crashed.
`RUN_VM_SLOTS` (`Settings`, server-only) caps concurrent run VMs host-wide, mirrored into a Prefect
global concurrency limit (`services/runs/limits.py`) the run flow acquires before launching, and
doubles as the library's own `max_vms` cap, so one setting feeds both and there is no cross-knob
mismatch to check at boot. Every run, on any runtime, also holds its project's size-1
`project-run-<id>` limit, so a second run on the same project waits QUEUED instead of hitting a
workdir-busy refusal. A run waiting on either limit stays QUEUED and alive rather than blocking or
crashing: `limits.py` acquires both through explicit lease primitives (a per-attempt timeout to
acquire, a background renewal while held, release by id) instead of Prefect's own `concurrency()`
context manager, and the run flow bumps the row's `heartbeat_at` every ~30s while it waits, so the
reconciler (`services/runs/reconcile.py`) reads a fresh-heartbeat QUEUED row as alive and never
promotes it to RUNNING on Prefect's say-so alone — only the row's own `launch` step does that. The
lease id lives on the row itself (`Run.concurrency_lease_id`), so when a flow dies mid-wait or
mid-run, the reconciler renews that stored lease before dispatching adoption, and the adoption flow
resumes holding the same slots rather than racing a fresh acquire against the dead flow's still-live
lease.

### Scenarios (frozen states for checking a change by eye)

`scenarios/<name>/` holds a project recorded from a live local-mode instance at a state
worth returning to (`scenarios/README.md`): the rows as `rows.json`, the project's
`.pypsa-app/` tree and each uploaded network's record. `uv run pypsa-app --scenario <name>`
restores it into a fresh data dir (replayed through the ORM after this build's migrations,
ids verbatim, the restoring user as owner, record paths re-based, the recorded data dir
rewritten in the stored parts and model history) and opens the browser on the scenario's
`open` path; `--scenario all` restores every one as its own project. The state is the one
before the step under test; the next turn runs live with the recorded history.
`python -m pypsa_app.scenarios record <project> <name>` freezes a project while the server
runs. Runless by design, provisioned projects only, `scenarios/local/` for private ones.
The package is `src/pypsa_app/scenarios/` (`manifest`, `record`, `restore`).

### Test suites

Four suites, only the first two of which `make check` runs:

| Suite | Where | Needs |
|---|---|---|
| Backend unit/in-process | `tests/` | nothing (sqlite; postgres too when `TEST_POSTGRES_URL` is set, redis when `TEST_REDIS_URL` is set) |
| Frontend component | `frontend/app/src/**/*.test.tsx` | nothing |
| Black-box integration | `tests/integration/` | the compose stack (`make test-stack-up`); sandboxed on a KVM host, `unsafe-process` otherwise |
| Browser e2e | `e2e/` (Playwright, top-level: it tests the stack, not the frontend package) | the same stack |

The integration suite is carried by a marker: `pyproject.toml` sets `addopts = "-m 'not integration'"`
and `tests/integration/conftest.py` auto-marks everything under the directory, so a plain
`uv run pytest` never touches it and a later `-m integration` re-selects it. It is strictly
black-box — HTTP only, real auth endpoints, no app imports, no DB access.

In CI the two stack suites share one stack boot: the `Integration` job brings the stack up once,
then runs the Playwright journeys and the integration suite back to back against it, e2e first,
each as its own step that runs whenever the stack came up, so a failure still names its suite.

The integration suite runs in two shapes. On the blacksmith-hosted `Integration` job it runs
`unsafe-process`: no `/dev/kvm`, so tool calls and workflow runs execute directly in the
containers and the tests taking the `sandboxed_stack` fixture (in `test_agent_tools.py` and
`test_microvm_runs.py`, each also has "any stack" tests that run in both shapes) skip. On the
`Integration (KVM)` job the stack comes up sandboxed and the `sandboxed_stack` tests run for real.
One env var keys the shape-dependent behavior: `PYPSA_APP_TEST_REQUIRE_SANDBOX=1` fails the
`sandboxed_stack` tests instead of skipping them when the fixture finds the stack isn't sandboxed
(set on the KVM job so a regression there fails loudly instead of quietly skipping back to green).
The stack's assistant talks to a scripted fake model (`tests/helpers/fakellm.py`, service `fakellm`)
instead of a real provider, wired in by the `compose/compose.fakellm.yaml` overlay: the
`Makefile`'s `COMPOSE_TEST` and `COMPOSE_ISO` always add it, `COMPOSE` (the dev stack) and the
preview stacks never do, so only test stacks ever talk to the fake instead of a configured
provider.

In the unit suite, the Prefect test harness is marker-gated: tests that submit or execute Prefect
flows (or read flow-run state through the API) carry `pytest.mark.prefect` (usually file-level
`pytestmark`), which lazily boots the shared session harness; unmarked tests skip the ~4s boot and
any flow submission from one raises a RuntimeError telling you to add the marker. Shared test
helpers live in the `tests/helpers/` package (`git`, `wait_for`, flow/agent/network fixtures) —
extend those instead of redefining per-file `_git`-style helpers.

CI and `make check` run the unit suite under pytest-xdist (`-n auto --dist loadgroup`); `addopts`
carries no `-n`, so a single-test run stays serial. Every worker collects on its own, so parametrize
ids must be deterministic (no `uuid4()` in a param), and tests sharing one external resource carry
the same `pytest.mark.xdist_group` (the `db_engine` fixture's postgres leg is group `postgres`).

Sandbox tests carry `pytest.mark.kvm` and are gated the same way in `tests/conftest.py`: skipped
locally without a usable `/dev/kvm` and a guest image, but `REQUIRE_KVM_TESTS=1` turns that skip
into a failure. `.github/workflows/checks.yaml`'s KVM jobs run on Blacksmith x64 runners
(`blacksmith-2vcpu-ubuntu-2404` for `Sandbox (KVM)`, `blacksmith-4vcpu-ubuntu-2404` for the
stack-booting jobs), whose Firecracker microVMs all expose `/dev/kvm`. `Sandbox (KVM)` sets that
env var, so a collection bug that silently drops every `kvm` test fails
the job instead of passing green — pytest exits 5 when a marker selects nothing. The udev-rule step
is shared with `Integration (KVM)` through the `.github/actions/enable-kvm` composite action, which
fails the job outright when `/dev/kvm` is absent or stays unwritable, so neither required check can
go green having skipped the microvm suite. Both jobs are meant to be required checks; branch
protection is configured out of band, not in this repo.

The `slurm-ssh` compute backend has its own opt-in stack shape, alongside the KVM one:
`SLURM_STACK=1 make test-stack-up` adds the Slurm fixture cluster (a single-node
slurmctld/slurmd/slurmdbd container, `tests/integration/fixtures/slurm/`) alongside the
base local backend, and `make test-integration-slurm` runs just the tests carrying
`pytest.mark.slurm` against it (`-m "integration and slurm"`). `PYPSA_APP_TEST_REQUIRE_SLURM=1`,
mirroring `PYPSA_APP_TEST_REQUIRE_SANDBOX`, turns the `slurm_backend_id` fixture's skip into
a failure when the stack under test was booted without `SLURM_STACK=1`; the
`Integration (Slurm)` CI job sets it, so a stack that silently lost its slurm backend fails
the job instead of quietly skipping every slurm test back to green. The fixture account ships no pixi and a `slurm` Snakemake profile, so the suite covers the bootstrap from nothing.

Both stack suites bootstrap the *first admin* through `POST /api/v1/auth/setup`, which succeeds
exactly once per database. So `BOOTSTRAP_USER` in `tests/integration/conftest.py` and `E2E_USER` in
`e2e/helpers/api.ts` **must hold identical credentials** — whichever suite runs second falls through
to `/auth/login` with them. Changing one without the other breaks the other suite on a warm stack,
and the `Integration` CI job, where the integration suite runs second on the e2e suite's stack,
catches it on every PR.

Runs are exercised against a fixture Snakemake workflow in `tests/integration/fixtures/workflow/`.
`scripts/build_fixture_repo.sh` packs it into a bare repo under `data/fixture-repo/`, which the
`gitserver` container in `compose/compose.test.yaml` serves over dumb HTTP as
`http://gitserver/workflow.git` — a real https-free git URL that the app's http(s)-only workflow
check accepts, so no test-only seam exists in production code. The fixture ships a committed
`pixi.lock`, so runs install the conda env from it instead of paying a full solve.
`build_fixture_repo.sh` rebuilds only the inner `workflow.git`, never `data/fixture-repo/` itself,
so the `gitserver` bind mount (that directory) stays valid across rebuilds and a rebuild goes live
with no container restart. `make test-stack-up` re-runs it, safely, once the stack is already up.

Both suites must stay re-runnable against a stack that is never reset: unique names everywhere, no
assertions on list length or emptiness.

Pre-commit is the lint gate repo-wide (`make check` and CI's Pre-commit + Mypy job both run
`pre-commit run --all-files`; pyproject excludes still govern what ruff, one of its hooks, skips).
`tests/` is ruff-clean, with `SLF001` (private-member access) exempted under the shared
`{test,tests,examples,doc,docs}/**` per-file-ignore block, since tests legitimately reach into
private members.

## Architecture

### Two deployment modes (`MODE` setting)

- **local**: Single-user, SQLite, ephemeral Prefect under data_dir, auth off. Installed as a Python package. The assistant runs as a subprocess the backend spawns and supervises (`services/agent/local_process.py`), reached over a private Unix socket, the same HTTP surface as the server-mode agent container. Its env surface is `MODE` + `DATA_DIR` + `PIXI_PATH` + `KNOWLEDGE_DIR` plus the both-mode concurrency knobs (`WORKER_CONCURRENCY`, `RUN_CONCURRENCY`); every other setting is server-only and is rejected with "is a server-mode setting".
- **server**: Multi-user Docker stack with PostgreSQL, Redis, a Prefect server + worker, and auth. Auth only exists in server mode, while the assistant runs in both; the local settings router only in local mode (why the OpenAPI dump merges both).

### Backend (`src/pypsa_app/`)

Runner owns both execution shapes: per-job transports and per-call `runner.percall`. The backend reaches per-call execution through `services/execution.py`, over HTTP to the agent: the spawned subprocess in local mode, the agent container in server mode. Both host the assistant and per-call execution; `services/agent/endpoint.py` says where it is.

The full module inventory (one line per file, from its docstring) lives in `docs/architecture.md`,
regenerated by the `generate-architecture-docs` pre-commit hook whenever a module's docstring or a
feature-barrel comment changes; read it for what a given module does instead of duplicating that
here.

Placement rules the inventory doesn't carry: new agent-facing services go in `services/agent/`; a new
agent need goes on the public API as a route marked `SCOPED_CREDENTIAL_ROUTE` (`backend/auth/credentials.py`),
and a private module under `routes/agent/backchannel/` (taking `get_turn_context`, `api/backchannel_deps.py`)
only with a row in the `docs/threat-model.md` inventory, a gate `tests/test_backchannel_inventory.py` enforces; the
agent's credential, the sandbox boundary and the convergence rule are documented there; `backend/kernel/record.py` is the only module allowed to import
datarecord (`only-record-imports-datarecord`), and `kernel/record_views.py` builds the SQL views over an opened record; `backend/kernel/workdir.py` is the only module allowed to touch workdir paths. Agent
tools never write a project path with host Python: writes go through the executor seam
(`Executor.write_text`, or `stage` for a command's inputs), so under the `microvm` runtime
the VM mount table stays the one write policy.

Import direction is a mechanical gate, not just a stated rule: `[tool.importlinter]` in
`pyproject.toml` holds the contracts, enforced by the `lint-imports` pre-commit hook, and
`docs/architecture.md`'s `## Import contracts` section renders every one with its ignored
imports (regenerated on any `pyproject.toml` edit), so read it instead of expecting edges here.
`backend-layers` orders the backend packages and `service-domains` the service packages within
it; `runner-standalone` and `agent-standalone` keep runner and agent free of the app;
`runner-toolkit` makes every runner module public except the execution internals the local
`ComputeBackend` adapter alone reaches (a new runner module is public by default);
`backend-never-imports-agent` keeps the backend off the agent; the shared models, `ErrorCode`, knowledge card loader and skill names live in the standalone `src/agent_contract` package (`contract-standalone`) that both sides import. On dev the contract carries sanctioned ignores for the Context tab (`knowledge_docs`), the sessions route's tool specs and the session service's study-type check, which read the agent package in-process by design — to settle before those features move to main. `agent/subagents.py` holds the in-process subagent primitive (`define`,
`register`, `delegate`, and the boot-time `verify_registry` check against the context tree).
Two subagent mechanisms coexist: `src/agent/subagents.py` is main's in-process `delegate`
primitive, whose one user is the diagnostician (`agent/runs_tools.py`'s `diagnose_run`); the
assistant's other nested agents (`scoper.py`, `runner.py`, ...) run through `src/agent/subagent.py`'s
`run_nested`, a bridge onto the same delegation events, slots and tree budget, and register in
`src/agent/nested_agents.py` for the Context tab. Each converges onto `delegate` with its own slice.

The assistant's knowledge base is the `src/pypsa_app/knowledge` submodule (private
`lkslab/zygon-knowledge`), shipped as `pypsa_app` package data and read in place at
`settings.knowledge_path` — bump the gitlink to ship new knowledge content. Cards are re-read on
every call, so edits under that path are live. To work on a sibling `../zygon-knowledge`
checkout instead, local mode sets `KNOWLEDGE_DIR=<path>` (gitignored `.env`, read on the next
`uv run pypsa-app`; in the Docker stack the checkout must be visible at the same path in the `api`
and `agent` containers), and the Docker dev stack bind-mounts it over the submodule path through a
gitignored `compose/compose.local.yaml` that `make dev` layers on when present. The gitlink is
still what ships. `src/agent_contract/knowledge.py` resolves cards under that root and the
two research dispatches (`src/agent/scope_tools.py`) are hidden when the turn carries no knowledge
config. The Docker image and the wheel refuse to build without the tree (`make knowledge`
initialises it; CI uses the `KNOWLEDGE_REPO_TOKEN` Actions secret), so unit tests never need it and
point at `tests/fixtures/knowledge` instead. The tree's layout is `topics/` (one card per topic, a
`models[]` section per model), `carriers/<book>/` (one card per technology or demand, two books, not
wired to topics: the scoper lists them on demand), `methods/`, `data_quality/<model>/countries/`,
`policy/` and `basemaps/`; `archive/` is never read (`baselines/` is legacy, no longer read). There is no version
marker: a topic is listed for a model when it has a section for it, and everything outside
`archive/` is usable.

`src/agent/context/` is the assistant's whole instruction text, markdown instead of Python string
constants (main's #323 system): a root `SYSTEM.md` (Bob's identity, the citation rule and the
knowledge rules), one `agents/<name>.md` per agent (YAML frontmatter plus the body), the skills
under `skills/<name>/SKILL.md` (`study` and `playground`, each a body and the `allowed-tools`
toolsets it brings), and the `fragments/<name>.md` that code renders
with the values only it has (`$placeholder`s: paths, workflow status, the tile, the landing state,
the study's stage blocks, monitor state). An agent's `mode` is `primary` (`bob`, the `default` and
the only one; its `tools:` names the toolsets it always sees), `nested` (the assistant's own nested agents, below: the body is
the instructions, `request_limit` the cap, while the typed input and output, the tools and the
dispatch tool stay in their module, which reads `TREE.nested(name)`) or `subagent` (main's
`delegate` primitive, the diagnostician). `src/agent/context.py`'s loader (`load_tree`, the
packaged `TREE`) parses and validates the tree at import, so a malformed file refuses to boot
instead of failing at first use; tests point `load_tree` at fixture trees under
`tests/fixtures/context/` instead, and read the words a test pins off the tree through
`tests/helpers/prompts.py`. The rule: every instruction text lives in the tree; tool docstrings,
tool results and errors, and dispatch-prompt field labels stay in code.

The assistant is one agent, Bob, and there are no modes to switch: his context adapts per request
to the turn's state and to the skills in effect. `src/agent/tools.py` holds the one module-level
`Agent`, whose `TOOLSETS` map every name `agents/bob.md`'s `tools:` or a skill's `allowed-tools`
may use to a toolset (two are filtered views that yield to their full toolset once both are in
effect: `analyse`, the run tools' results analyst alone, Bob's own; `figure`, the scripted
chart-of-your-own tools, the playground's; `study` holds the study skill's `promote_network`,
`show_assumptions` and `attach_figure`), and `_visible` is the one gate each is wrapped in: a tool
shows only while the turn has not halted and Bob's config or a skill in effect names its toolset,
with each tool's own `prepare` hook (project, exec, knowledge, stage) on top. The model loads a
skill with `load_skill` (`src/agent/skill_tools.py`, behind a halt-only gate), which adds it to
`TurnDeps.skills`, so its body joins the instructions and its tools show from the next step on.
The session's `AgentSession.skills` column is the whole skill set, nothing derives skills from
state: `open_spec` snapshots it into `TurnSpec.skills` and the turn request carries that. Every
change is a write: `services/agent/skills.py`'s `record_loads` unions in a turn's loads when it
completes, and a session opened from the playground tile is created with `playground` recorded
(its tile line has the model load the method). The study is in effect once loaded, and it closes when its submission's networks are imported (`services/agent/handover.py`
promotes them, `Network.source_run_id`, and `close_study` drops the recorded load; only a later
load reopens it). The instructions are
`src/agent/prompt.py`'s `compose`, re-read on every model request, which the Context tab
(`knowledge_docs.instructions_text`) renders through the same `instruction_blocks`: Bob's root and
body and the skill catalog, the project sentence (at the workflow's status), the user's backends
when there is a choice and his landing block, the body of every skill in effect, then, with the study
in effect, its manner, core and stage block (the chat block without a project), with the
playground the toy index, then the tile the chat was opened from, the session's own instructions
and the monitor notice. A skill loaded mid-turn therefore widens that same turn: saying yes to a
study, or asking how the merit order works, is answered by the next step of the same reply.

Bob works from the landing state: a network in the project, a `specs.yaml` as context (filled by
the study, or the empty scaffold `ensure_specs` writes at session creation) and the project's
workdir. The turn carries that state as `ProjectDirInfo.networks` and `.specs`
(`services/agent/landing.py`'s `landing_state`, read in `turns._build_payload` so the resume turn
after a handover already lists the promoted networks; the same summary backs the agent's
`GET /agent/networks`, `solved` read per call off the record's output frames since pypsa's
`objective` never survives the record round trip), and `prompt.landing_text` renders it with a
State line (a study's results / the user's own network / no network yet). His own toolsets are the
scoper's dispatches, `analyse`, the network analyst's `plot_network`, the report tools
(the `core` toolset in `src/agent/tools.py`, see the Findings paragraph below) and `src/agent/project_tools.py`'s
floor (`list_networks`, the clone tools, `read_file`). On the handover resume he dispatches
`analyse_results` on the run unasked (it needs the exec config, which a completed study implies);
in a session the user brought a network to he offers the basic network plots unless the first
message asks for them. The study skill brings the run tools, the artifact, check, bundle and runner
toolsets, upstream's dispatch toolset, the plot registry and its own `study` toolset; its text is
`skills/study/SKILL.md` (a short orientation) and the `study-manner`, `study-core`, `chat` and
`stage-*` fragments: the core is the specs contract of a project session, `chat` the block of a
session without a project (no Findings there), and one block per referee stage (post-oracle is the
failure path only: a passed submission closes the study before the next turn), so a turn reads only
the block for its stage. The backend computes the stage (`services/agent/stage.py`: post-oracle
once a bundle run completed, pre-bundle once the specs' pre-bundle keys are settled, scoping
otherwise) and passes it as `ProjectDirInfo.stage`; the toolsets' `prepare` hooks gate on it
(`submit_bundle` from pre-bundle; `promote_network`, `attach_figure` and the post-oracle
dispatches from post-oracle), and the artifact writes are checked at it.

The playground skill is for a user who wants a concept explained or a small what-if tried rather
than the project's networks read or a study built; its body is `skills/playground/SKILL.md` (the
teaching method and the toy script guide), its toolsets `toy` and `figure`, and the prompt carries
the toy index while it is in effect. Its tools are `src/agent/toymodel_tools.py` over the knowledge
submodule's `toymodels/` shelf (`src/agent_contract/knowledge.py`'s `toymodel_*` loaders, path-guarded like
the cards): `list_toy_models`, `open_toy_model` (card plus `results.yaml` values), `read_toy_code`,
`show_toy_figure` (a committed `figures/<id>.json` posted as a scriptless project figure bundle, a
live `custom-figure` chip), `run_toy_script` (a rerun with changed knobs through
`create_figure_impl`, regenerable; `figure_run.run_figure_script` takes the knowledge root as an
extra read-only path for the microVM, the host runtime reads it as-is), plus
`create_figure`/`regenerate_figure`; a toy chart that carries a point is filed with `edit_report`.
The Context tab serves `toymodels`, `toymodels/<slug>` and `toymodels/<slug>/model.py`.

Neither agent reads a card, queries a table, debugs a run or draws a figure itself:
it dispatches a nested agent as a tool and relays the typed brief. `src/agent/subagent.py`
(`run_nested`) runs every nested agent on the turn's model, tree budget and delegation slots, capped
in requests, with its tool calls pushed onto the turn's event queue tagged `agent`/`parent_id`
between `delegation-start` and `delegation-end` (so each run leaves an `agent_runs` row), which the
Context tab lists under the dispatching call; `src/agent/nested_agents.py`
registers each one so the tab can also show its instructions (its `agents/<name>.md`, `mode:
nested`) and tools (`subagents/<name>/...`). The agents:
`scoper.py` (`scope_question`: data quality, one topic card with its approach, trade-offs and
limitations, the carrier cards the question or its `carriers` argument names, the topic's methods,
over `knowledge_tools.py`'s impls; every topic can be modelled, the approach is what the
consultant affirms the study with, the trade-offs (where the study spends resolution, compute and
scenarios) it raises at the scoping question each bears on, the limitations
what it states once specs.yaml is complete, a data-quality flag is only an absent family the
answer rests on, and a brief with `carriers_needed` tells it to settle the specs' `carriers`
key: which technology, dispatching again with it, or none in particular, null), `policy_researcher.py` (`research_policy`: coverage then rows, over
`policy_tools.py`'s impls, each item carrying the name, source URL, table and record id a Policy
Context bullet needs; dispatched in pre-bundle from the specs' `policy` key, the last scoping
key, and at scoping only when the user raises a policy), `diagnostician.py` (main's `delegate` subagent behind `runs_tools.py`'s `diagnose_run`:
`failed_jobs`, inspection, a dry-run-validated config fix, over `exec_tools.py`'s impls; never
dispatches), `results_analyst.py` (`analyse_results`:
reads the set's solved networks with pypsa through `workdir.py`'s `run_python`, has the app draw
each of the four Results charts (or writes one as a `figure.json`) and stores it as a scriptless
project figure bundle carrying its anchor name, returning the numbers, each chart's `::figure`
directive and a `headline`/`gist` pair per figure the dispatching agent files in Findings as they
are), `network_analyst.py` (`plot_network`, Bob's: charts one project network by id without the
sandbox; it reads the network's summary over `GET /agent/networks` and has the app draw its
standard figures through `POST /agent/networks/{id}/figures`, where
`services/agent/network_charts.py` computes the payload off the record, `net-structure`
(conversion graph), `net-capacity` (bars), and for a solved network `net-energy-flows` (sankey)
and `net-dispatch` (`net-capacity-map` only on request, since the workspace opens the map lens
on import), through `network_figures.draw_network_figure` and
the figure templates, returning the figure plus a `summary` the analyst quotes; ad hoc charts go
through `POST /agent/networks/statistics`, `n.statistics` by name with an app-side `resample`,
capped, and `draw_figure`, which needs no exec config since only a regions file needs the
checkout) and `runner.py` (`compile_bundle`: the only writer of `bundle.yaml`,
iteration 1 at pre-bundle and every later iteration, a diagnostician fix or a user's refinement or
sensitivity; it reads `specs.yaml`, the topic, carrier and method cards the specs names, writes
through the artifact back-channel, works down the referee's verdict and previews the fold through
`GET /agent/bundle/preview`, so the bundle contract lives in its instructions and nowhere the
consultant reads). The consultant's own artifact writes are `specs.yaml` only (its free-form
`notes` key carries confirmed facts the runs must respect that no typed key holds), its self-check
is `check_specs`, and `submit_bundle` gates on the specs and bundle checks, never on Findings.

Findings is the session's report (`AgentSession.report_id`, a `Report` row named "Findings",
created by the first write, `services/agent/session_report.py`): a plots-only best-of of the
charts the chat produced, kept by whichever agent is active through the `core` toolset
(`read_report`, `edit_report`, `save_report`, always visible, listed in `bob.md`'s `tools:`) over
the reports back channel (`routes/agent/backchannel/reports.py`). The model owns the markdown: the
document's shape (`### <headline>`, a gist, one chart directive) is taught in `SYSTEM.md` and
nowhere else, `edit_report` replaces one quoted snippet without an `updated_at` token, and
`save_report` rewrites the whole document against the latest token (a stale one returns a 409
with the current copy). The first write locks the session row so two concurrent first writes
create one report. The rule `bob.md` and the tool docstrings carry: a significant new figure
(an analyst's charts, a `plot_network` chart, a toy chart that carries a point) goes in the same
turn unasked, said in one line; a nicer version of a chart already in Findings is offered as a
swap and replaces that finding on yes, never beside the old one. `agent/events.py` turns an
`edit_report` or `save_report` tool event directly into a `report-ref` event, which the turn
stores as one part per report (`turns._take_ref_part` dedupes by report id) and the frontend
uses to refresh an open report tab. There is no referee for Findings and no report
artifact: `ARTIFACT_NAMES` is `specs.yaml` and `bundle.yaml`.
A submission executes as one run in upstream pypsa-eur's `run.scenarios` form
(`services/agent/bundle.py`): one folded base config, one scenarios file of per-scenario partial
configs, `run.name` the specs' scenario list, and `run.shared_resources.policy` decided by the
harness (`model_profile.sharing_decision`: `base` unless a scenario changes a key a horizon-free
rule reads, then `false`); the referee refuses `run.*` and `custom_rules` in bundles and method
cards and refuses per-scenario `foresight`, `planning_horizons` and `data.*`, which pypsa-eur fixes
for the whole submission. A submission never writes the workflow checkout: method payloads, bundle
code/rule changes and data files are staged into its own submission directory
(`services/agent/staging.py`, written through `workdir.py`), reach the run via the fork's
`custom_rules` include key and the folded config, and `run.prefix` namespaces its outputs per
submission. `GET /agent/runs/{id}` carries a failed run's log tail and a bundle run's submission,
every scenario with the network it produced and the scenarios the workflow reported failed, so the
analyst and diagnostician self-serve.

- **Replicas.** api replicas hold no per-process state a second replica would break. Periodic work either claims rows (`claims.claim`/`claim_due`) or takes an advisory xact lock (`try_advisory_xact_lock`). Rows the api owns in flight carry an owner instance id that the reaper fails once its heartbeat is stale. Only `TickHealth` stays per-process, by design: it reports its own replica's tick. The agent is the one stateful tier, a single replica.

Workflow profiles live as `backend/workflows/profiles/<id>.yaml`, one file per model. That file
is the repo pin and retrieved inputs plus the result-path templates and specs rules.
Adding a profiled model is a new YAML file. A workflow without one runs with generic bundle and referee behavior.

### Frontend (`frontend/app/`)

The feature-domain inventory lives in `docs/architecture.md` alongside the backend's, regenerated by
the same `generate-architecture-docs` hook from each domain's `index.ts` barrel comment; read it for
what a given feature domain exposes.

Barrel and import rules: one feature domain per `src/features/<domain>/`, each with a curated
`index.ts` barrel (named re-exports, no `export *`); cross-feature and chrome→feature imports go
through the barrel, intra-feature imports stay relative, and dynamic `import()` keeps deep paths for
code splitting. `.oxlintrc.json`'s `no-restricted-imports` rule enforces this at lint time (`npm run
lint` = `oxlint --deny-warnings`, zero warnings), with overrides for tests
and the files that legitimately lazy-import deep feature paths. The
README's Frontend section documents the full layout and conventions (persisted stores, dialog host,
error surfacing); read it before larger frontend work.

### Agent turns

The api opens a turn (the streaming row commits first), hands the request to the agent (`POST /turns`, 202), and the agent runs it detached, pushing numbered events to `/agent/turns/{id}/push`. Events land in the turn log (Redis Streams, or memory in local mode), and any api replica serves the SSE from it, resuming on `Last-Event-ID`. Cancel is a flag on the row that the agent reads off its next push ack.
Report cell runs take the same shape: the api inserts a `report_runs` row (one running per report, partial unique index), the agent runs the job detached and pushes to `/reports/{id}/runs/{run_id}/push`, and the reaper errors a stale heartbeat.

### Project workdirs

A project's workdir *is* the workflow git checkout: repo content at the root, so a rule's
`results/output.txt` lists as `results/output.txt` with no prefix. Provisioned projects live under
`{projects_root}/{project_id}`; registered projects (local mode, `Project.path` set) use the user's
own directory in place. The app is a guest in registered directories: runs execute the working tree
as-is on any backend the user may use with HEAD recorded per run, git state is never mutated, and
the app's only writes are `.pypsa-app/` content, the `*.record/` directory it converts next to
a network file (and, for an upload, the record in the project's `networks/` folder), the idempotent
`.pypsa-app/` and `*.record/` lines in `.git/info/exclude`, and, after a run on a remote backend, the files that run produced, pulled
newer-local-wins and never deleting anything local. Delete only unregisters. Identity lives in
`.pypsa-app/project.json`, so a moved directory reattaches to the same project row on
re-registration; a checkout without one at a path the app already knows was deleted and cloned
again, and nothing survives that (the stale project and its contents are deleted before the new one
is created). App-owned
state lives in a git-excluded `.pypsa-app/` inside it (`project.json`, the run
control files runner writes, and project-owned figure bundles under `figures/<id>/` (a
script's output, or an app-drawn chart with an empty `generate.py` and `regenerable: false`), each
holding `figure.json`, `generate.py` and `meta.json`). Main's chart recipes coexist on dev: a
chart can also be a stored recipe row in the DB, drawn live from the networks' records, with no
bundle directory. A session's own figures — opaque uploads a
tool call drops into chat, `.png`/`.svg` only — live under its own session dir instead, distinct
from a project-owned bundle. For a provisioned project the `.pypsa-app/` container is created
eagerly at project creation (and the session dir at session creation), so the assistant's artifacts
(specs.yaml, and the Findings report row) work before any workflow clone; the workflow checkout is cloned lazily
(`clone_workflow`, an init+fetch into the pre-existing container) and only runs and config writes
gate on it via `has_workflow`, never artifact or figure ops. Listings and file resolution hide
every dot-prefixed segment, so `.pypsa-app/`, `.git/` and `.snakemake/` never surface through the API.
`backend/kernel/workdir.py` is the only module allowed to touch workdir paths. The app
hands runner and the agent the resolved absolute path (`workdir_path`, `ProjectDirInfo.workdir`);
neither derives a project directory from an id.

### Execution flow

Client → FastAPI → the run flow (`tasks/run_flow.py`) → `ComputeBackend`. Every run, local or
HPC, is one Prefect flow run — the flow-run id is the run id, so the flow loads its own row
instead of being handed one — and executes the same four Prefect tasks (prepare, launch, monitor,
finalize) over a synchronous `ComputeBackend` protocol (`services/runs/compute/`) whose vocabulary is
runner's own pydantic models: `LocalComputeBackend` wraps runner's `ShellBackend`,
built from the app's `RUN_*` settings, running in-process over `unsafe-process` or a `microvm`
transport (the same `/dev/kvm` mechanism the agent container uses) in both deployment modes now.
The api process only ever constructs the adapter; the worker's own per-flow instance lazily starts
the shell, and so pays any guest-image boot probe, on its first `create`. `launch` and `monitor` only observe
(the RUNNING move, events, console, heartbeats): `monitor` tails the backend's console and event
streams by byte offset, appending console text to the app-side log (`services/runs/storage.py`) and
projecting events onto `run_jobs` rows (`services/runs/record.py`). The flow computes its ending
once, and `finalize` pulls the results back under a heartbeat inside the held lease, then writes
the flow's one terminal status and fires the callback, so a terminal row means the hub workdir
holds the outputs and a failed pull settles FAILED. The reconciler and the cancel service remain
the only other terminal writers. The tick loop (`run_sync_interval`) is the crash net. The same
loop also enforces `RUN_MAX_QUEUE_AGE` and `RUN_MAX_DURATION`, writing `status_reason` on the
forced terminal it produces, and its health (consecutive-failure escalation) lives on
`app.state.tick_health`. Every status change of an existing run row goes through `transition()` in
`services/runs/status.py`, a guarded conditional UPDATE, so exactly one writer wins and fires the
completion callback; a row settled by anyone else
is a command the flow obeys by stopping its job. Only the QUEUED insert in `dispatch.py` writes a
status elsewhere.

## Config

- `compose/.env.local` — tracked dev config for the compose stack: Docker infrastructure vars and local overrides only.
- `compose/backends.yaml`: the compose stack's compute backends (`slurm-ssh` entries, alongside the reserved `local` sentinel every stack gets for free), mounted at `BACKENDS_FILE` and synced into typed `compute_backends` rows at boot. The persistent dev.pypsa.org stack reads an infra-owned `/etc/pypsa-app/cluster/backends.yaml` through `compose.dev.yaml` instead, so previews never see a cluster. Local mode reads `data_dir/backends.yaml` by default and adds its `local` sentinel ahead of the file's entries. A `slurm-ssh` row's `ComputeBackend` (`services/runs/compute/slurm_ssh.py`) drives the cluster over the system `ssh`/`rsync` binaries, including `collect`, the pull back to the hub.
- `.env.example` and settings docs are generated by `scripts/generate_settings_docs.py`; regenerate after editing `settings.py`.

### Creating runs via API

Runs are created via `POST /api/v1/runs/` with a JSON body. The `Accept: application/json` header is required (otherwise the SPA catch-all serves HTML). Every run belongs to a project and executes in that project's workdir. A project needs a workflow before its first run: `POST /api/v1/projects/{id}/workflow` with `{"workflow": ...}` clones it in the background, then poll `GET /api/v1/projects/{id}/workflow` until its status is `ready`. Key fields:

- `project_id` (required): UUID of the project the run belongs to
- `configfile`: Path to config file in the workflow repo
- `backend_id`: UUID of the compute backend (use `GET /api/v1/runs/backends` to list)

**Validation run**: A normal run using `config/test/config.validator.yaml` as the configfile. This is a lightweight pypsa-eur config designed for quick validation. It is not a special app mode — just a specific config choice.

In local mode auth is off and no auth header is needed; in server mode log in through `POST /api/v1/auth/login` and send the session cookie.

```bash
# Example: validation run on the local backend, after cloning the project's workflow
# (server mode: log in first, `curl -c cookies.txt -X POST .../api/v1/auth/login -H "Content-Type: application/json" -d '{"identifier": "...", "password": "..."}'`)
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

## Previews (dev.pypsa.org)

`.github/workflows/release-docker.yaml` builds and pushes a per-SHA image to
`ghcr.io/lkslab/pypsa-app` on every PR that can change it and on `main`. A
reconciler in the separate infra repo watches those tags and deploys each open
PR to `pr-<n>.dev.pypsa.org`, stacking `compose/compose.yaml` +
`compose/compose.test.yaml` + `compose/compose.preview.yaml` (image-run
topology: pulls the tag instead of building, no host ports, routed through the
VM's traefik). The persistent `dev.pypsa.org` adds `compose/compose.dev.yaml`
on top and tracks `:main`, plus `compose/compose.preview-sandbox.yaml` (the image-run
counterpart of `compose.microvm.yaml`: exec, cells and runs in microVMs, guest images pulled
from ghcr at the app's short sha, `KVM_GID`/`SANDBOX_TAG` from the reconciler). The reconciler seeds a fresh deploy with
`scripts/preview_seed.sh` and posts the sticky preview-URL PR comment with
`scripts/preview_comment.sh`. `make check-compose` (`scripts/check_compose.sh`)
validates every stack shape renders, without starting anything.

## Code Style

- **Python ≥3.13** required. Relative imports are banned (`ban-relative-imports = "all"`).
- **Ruff** enforces extensive lint rules including type annotations (ANN), bandit security (S), and no-print (T20). See `pyproject.toml [tool.ruff.lint]` for full list.
- Commits follow conventional commits format (e.g., `fix:`, `feat:`, `refactor(backend):`).
- **Routes.** Routes are thin adapters over services, holding only HTTP concerns: dependencies, cookies, background tasks, response models. Queries, commits and refusals belong to a service. A route body that needs more than one service call plus response assembly is a signal to grow the service instead. `services/accounts/auth.py` and `services/accounts/users.py` are the reference shape. Routes never import from other route modules; shared HTTP helpers live in `api/utils/`, everything else in a service. The `route-thinness` pre-commit hook (`scripts/check_route_thinness.py`) fails any `sqlalchemy` import other than `Session` and any attribute call on a `Session` parameter under `api/routes/`, and ruff's `TID251` ignore covers only the `api/` top-level modules (listed by name, since ruff's `*` crosses `/`) and `api/utils/`, so `fastapi.HTTPException` is banned in routes.
- **Errors.** Services, tasks, filters and utils raise `DomainError` subclasses from `backend/errors.py` or their own module, never `fastapi.HTTPException` (ruff `TID251` enforces it outside the `api/` top-level modules and `api/utils/`, `main.py`, `auth/`, `ratelimit.py`; see the Routes bullet). `api/error_handlers.py` holds the only translation to HTTP; routes call services bare and never `try/except` a domain error to re-raise it as HTTP. Background flows and `sanitize_task_error` render `DomainError.detail` verbatim, so the detail is client-facing: name the artifact or the rule, never a filesystem path.
- **Broad excepts.** `except Exception` is allowed at four kinds of site: cleanup-then-reraise (`unlink`/`rmtree`/`rollback` then bare `raise`, no log needed); a best-effort side effect whose failure must not fail the caller (cancel, callback, cache access, startup backend probe); fault isolation so the rest of a batch, loop, flow wrapper, or referee check proceeds; a liveness probe whose `False` return is the whole report. Every swallow logs at WARNING or above with `exc_info=True` and the subject id (run, task, key), or records the failure in the result the caller reads (a referee `Verdict`, a flow's error field). Probes log at DEBUG. `# noqa: BLE001` is legal only where the body neither re-raises nor logs with `exc_info`, and every such noqa carries a trailing reason.
- **Subprocesses.** Every subprocess goes through `backend/process/command.py` (`run_command`, `run_git`); no direct `subprocess` import elsewhere in `pypsa_app/backend`.
- **Authorization.** `backend/policy.py` is the only place a project role is computed; route dependencies (`api/deps.py`) resolve an `Access` once and services take it, never re-derive the role themselves. 404 when the caller holds no role on the project at all, 403 once a role exists but ranks below what the action demands. Admin capabilities are the four `Permission` members (`users:manage`, `backends:manage`, `system:manage`, `projects:manage_all`) — an instance-wide concern, separate from project roles. Membership writes go through `services/projects/members.py`, security-relevant events are audited through `backend/audit.py`, and which compute backends a user may run against is decided by `runs.access.get_user_backends`. See `docs/authorization.md` for the full model.
- **Logging.** Log context goes through `extra={...}` with the subject id; request/run/task ids come from `observability/correlation.py` contextvars and are never passed by hand.
- **Quality gates.** mypy strict and coverage span `src/pypsa_app`, `src/agent`, `src/runner`; pre-commit is the lint gate; `scripts/check_compose.sh` validates every compose stack shape.

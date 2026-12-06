# Testing

Four suites, only the first two of which `make check` runs:

| Suite | Where | Needs |
|---|---|---|
| Backend unit/in-process | `tests/` | nothing for the sqlite and fake-redis legs; a docker daemon adds real Postgres, redis and Garage (S3) (see [Real backends](#real-backends)) |
| Frontend component | `frontend/app/src/**/*.test.tsx` | nothing |
| Black-box integration | `tests/integration/` | the compose stack (`make test-stack-up`); sandboxed on a KVM host, `unsafe-process` otherwise |
| Browser e2e | `e2e/` (Playwright, top-level: it tests the stack, not the frontend package) | the same stack |

## Real backends

Tests that touch the database run on both dialects (`[sqlite]` and `[postgres]`), and the
tests that use redis run against a real server when one is available, the in-memory `FakeRedis`
otherwise. The session starts the servers itself with testcontainers, using the production images
(`postgres:18-alpine`, `redis:8-alpine`, pinned in `tests/support/backends.py`), once per session
and shared by every xdist worker.

- **Auto-detect.** With a reachable docker daemon both real legs are on. Without one, and
  without a pin, they skip and the session prints one summary line naming the skipped legs and the
  docker error.
- **Pin.** `PYPSA_APP_TEST_BACKENDS=sqlite|postgres|both` sets the legs explicitly. `sqlite`
  starts nothing and uses the fake redis; `postgres` and `both` start Postgres and redis.
  `PYPSA_APP_TEST_REDIS=fake|real` overrides redis alone, for the rare split.
- **Require.** A pin that names a real leg implies require: if its backend cannot start, the
  session fails instead of skipping. `PYPSA_APP_TEST_REQUIRE_POSTGRES=1` and
  `PYPSA_APP_TEST_REQUIRE_REDIS=1` do the same without a pin, as `PYPSA_APP_TEST_REQUIRE_SLURM`
  and `REQUIRE_KVM_TESTS` do for their suites. CI sets the pin to `both` and all three switches.
- **Overrides.** `TEST_POSTGRES_URL` and `TEST_REDIS_URL` win over everything: no container
  starts for that backend and the URL is used. Both get per-worker isolation too, so the override
  Postgres user needs `CREATEDB`, and the override redis needs a database per worker (worker `gwN`
  uses database `N+1`, so `-n 4` needs at least 5; the default is 16, raise it with
  `--databases`).
- **S3.** The third real leg is Garage, the production object store, started from the pinned
  `GARAGE_IMAGE` in `tests/support/backends.py`. `test_garage_image_matches_the_dev_compose_pin`
  keeps it in step with `compose/compose.dev.yaml`. It follows the other legs: auto-detect turns it on
  with a docker daemon, the `sqlite` pin starts no Garage, and `PYPSA_APP_TEST_S3=moto|real`
  overrides it alone, as `PYPSA_APP_TEST_REDIS` does for redis. `PYPSA_APP_TEST_REQUIRE_S3=1`
  (or `PYPSA_APP_TEST_S3=real`) makes a Garage that cannot start fail the session. Without Garage
  the store bucket falls back to moto. `TEST_S3_URL` wins over everything and starts nothing. Its
  format is `http://<key id>:<secret>@host:port/?region=<region>`. The key behind it needs
  create-bucket rights, and the suite empties the `store-<worker>` buckets it owns, so point it
  at a throwaway server.
- **Per-worker buckets.** Each xdist worker uses its own bucket, `store-<worker id>`
  (`store-main` without xdist), created on first use and emptied at the start of every test. The
  bucket client hard-codes `objects/<digest>` keys, so a key prefix would not isolate workers.
- **Moto fallback.** moto does not intercept the presigned PUT the publisher sends over urllib,
  so on the moto leg the hubstore substitutes a `put_part` that writes into the bucket directly.
  Over Garage the real PUT runs unpatched.
- **Who uses it.** `tests/support/s3.py` (`store_bucket`) serves the postgres leg's server-mode
  `db_engine` world and the hubstore. The sqlite leg's server-mode dummy bucket settings and the
  bucket client and tiering unit tests stay on moto.
- **Ryuk.** testcontainers' Ryuk reaper removes the containers even when a worker or the
  controller crashes. On a docker-out-of-docker runner it cannot mount the socket: set
  `TESTCONTAINERS_RYUK_DISABLED=true`. On Colima, set
  `TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE=/var/run/docker.sock` so local Ryuk finds the socket.
- **Per-worker databases.** Each xdist worker creates its own Postgres database on the shared
  server (named from the worker id) and keeps the per-test schema reset, so Postgres tests need no
  `xdist_group`. Redis is isolated per worker by database index and `FLUSHDB`, because
  `SessionStore` and the cache hard-code unprefixed keys. Pub/sub channels ignore the database
  index, so tests that publish still carry `xdist_group("redis")`.
- **The fixtures.** `redis_client` yields a real client on the worker's database when the real
  leg is on and the fake otherwise; `redis_url` is the real URL and skips when the leg is off.
  The fake keeps its fidelity test, which alone runs both legs.

The compose integration stack is unaffected and keeps `docker compose --wait`.

CI runs in tiers:

| Tier | When | Jobs |
|---|---|---|
| PR | every pull request and the merge queue; each job blocks the merge | `lint`, `compose`, `frontend`, `testbench`, `pytest-shard` (four shards, 30 min each), `pytest` (the fan-in that the ruleset requires), `kvm`, `integration` (fakellm) |
| PR with `ci:full` | a human adds the label, which re-runs the workflow | the PR tier, where `integration` adds its kvm and slurm legs |
| main | every push to main | `integration` (kvm and slurm) alone, then `push-images`, which moves the main and short-SHA image tags. A v* tag runs the Release workflow, which adds semver tags, latest, SBOM and provenance |
| nightly | schedule, or manual dispatch | three independent jobs on `ubuntu-latest`, each under its own cap and pinned to `PYPSA_APP_TEST_BACKENDS=sqlite` so no containers start (moto stands in for Garage): `slow` runs `make test-slow` (90 min), `scale` runs `make test-scale` on `tests/recordstats/test_scale.py` (120 min) and keeps the scale record cache, `bench` runs `make bench` (270 min) and uploads `benchmark-results` even when red. One nightly runs at a time; a second trigger queues. A manual dispatch takes `suite` (`all`, `slow`, `scale`, `bench`; default `all`). The scale network build peaks near 46 GB, above the runner's memory, as the workflow comment says |

## Layout

- `tests/backend/<pkg>`: mirrors `src/pypsa_app/backend/<pkg>` (`api/routes`, `services/<area>`, `agent`, `models`, ...).
- `tests/worker`: the job worker, tick and reaper; `tests/worker/jobs/run` is the run job.
- `tests/knowledge`: `src/knowledge`, the card and policy loaders and the gates over the shipped cards.
- `tests/runner`: `src/runner`; `tests/recordstats`: `src/recordstats`, the statistics suite.
- `tests/structure`: the structural rules (layering, boundaries, architecture docs, the [Rules](#rules) below), all built on the one AST walker in `tests/structure/walker.py`.
- `tests/support`: builders (`users`, `networks`, `study`, `waiting`, `jobs`, `settings`, ...) and the world fixtures (`worlds.py` for the app worlds, `vm.py` for the `kvm` world). `tests/support/fakes`: one fake per src protocol (`FakeComputeBackend`, `FakeTransport`, `fake_sdk`, `RecordingExecutor`, `FakeRedis`, `FakeSessionStore`, `FakeEnvs`, `fakellm`). A fake with a real implementation carries a fidelity test beside it (`test_transport.py`, `test_redis.py`, `test_session_store.py`, `test_fakellm.py`). Fakes stay out of `src`.
- `tests/fixtures`: shared data.
- `tests/integration`, `tests/benchmarks`, `tests/conformance`, `e2e/`: separate roots, each with its own marker or stack.
- A split file becomes a package named after it (for example `tests/backend/api/routes/runs`, `tests/backend/agent/loop`) holding its pieces, a `conftest.py` and a `helpers.py`. Every directory carries an `__init__.py`.

## Worlds

Every test runs in one of four named worlds.

- `engine_db`: a session on a freshly migrated database with the `system` admin seeded. Parametrized `[sqlite]`/`[postgres]`; the postgres leg runs on the worker's own database and skips while the Postgres backend is off. Service tests take it directly.
- `app`: the routers over `engine_db`, as the seeded admin. A module sets the `routers` fixture (`(router, prefix)` pairs) and, for settings fields every test needs, `settings_overrides`; a field one test needs goes through `settings_override(...)` in its body.
- `worker`: `drain_jobs(kinds=...)` (`tests/support/jobs.py`) runs claimed child-kind jobs in-process; `serving_worker` (`tests/support/worker.py`) runs a `Worker` with the agent runners in the test's event loop, for in-loop kinds.
- `stack`: httpx against the running compose stack (the `api`, `anon` and `member` clients of `tests/integration/conftest.py`), `tests/integration` only.

`tests/support/worlds.py` is registered by name import in the conftests of the roots that need it, and `tests/support/vm.py` by name import in the root `tests/conftest.py` (it imports `runner` only inside its fixture bodies), so the root conftest stays free of the app.

## Budget

The default `uv run pytest` run (no `-m`) is the dev loop and the PR gate. The PR tier
targets about 15 minutes wall across four shards (`-n auto --dist loadgroup` in each), and
`PYPSA_APP_TEST_SHARD=i/n` reproduces shard `i` of `n` locally. A test over about 30 s on its
own carries `slow`, as does any correctness test too
heavy for that budget. In the statistics parity suite the gate runs the `default`
case of every metric on every fixture and every case of the focused fixtures; every case that
varies an option, and every divergence check that computes a varied query outside the focused
fixtures, is `slow`.

## Markers

`pyproject.toml` sets `addopts = "--strict-markers -m 'not integration and not scale and not
benchmark and not slow'"`, so a plain `uv run pytest` skips those four and an unregistered marker fails collection. The seven below are the whole vocabulary. A command-line `-m` replaces the default and re-selects one
(`pytest tests/integration -m integration`).

| Marker | Meaning | Needs |
|---|---|---|
| `integration` | talks to the running compose stack | `make test-stack-up`; excluded by default |
| `kvm` | boots microVMs | `/dev/kvm` and a guest image |
| `fork` | reads `workflows/pypsa-eur` at the manifest's `pinned_ref` | the fork fetched with `make deps`; `REQUIRE_FORK_TESTS=1` fails instead of skipping |
| `slurm` | needs the Slurm fixture container | a stack booted with `STACK=slurm` |
| `scale` | statistics over a full-year hourly record | nightly workflow (`make test-scale`); excluded by default |
| `benchmark` | timed read-path cases with budgets | nightly workflow (`make bench`), serial; excluded by default |
| `slow` | a correctness test too heavy for the PR gate | nightly workflow (`make test-slow`); excluded by default |

`tests/support/knowledge.py` is the one pointer at the fixture registry (`tests/fixtures/knowledge`, with the model `alpha`): `FIXTURE_TREE`, `fixture_knowledge()` and `fixture_policy()`. App tests return `knowledge_dir=str(FIXTURE_TREE)` from their `settings_overrides` fixture.

The integration marker is carried by the directory: `tests/integration/conftest.py` auto-marks
everything under it. The suite is strictly black-box: HTTP only, real auth endpoints, no app
imports, no DB access.

**Jobs.** `tests/support/jobs.py::drain_jobs` runs claimed jobs in-process, the stand-in for the
worker loop; tests that enqueue a clone or run call it instead of spawning a child. The jobs
contract test (`tests/backend/test_jobs_contract.py`) runs the claim and job primitives on both
databases through `engine_db`: a `sqlite` leg and a `postgres` leg, which skips while the Postgres backend is off.
The worker seam for the assistant is in process too: `tests/worker/test_worker_lifecycle.py` mounts the
agent routes on an app and runs a `Worker` with the `turn` runner in the same
event loop, so a turn goes api route, job row, worker task, kept parts with no HTTP between them.

**KVM.** Sandbox tests carry `pytest.mark.kvm` and are gated in `tests/conftest.py`: skipped
without a usable `/dev/kvm` and a guest image, but `REQUIRE_KVM_TESTS=1` turns the skip into a
failure. The CI sandbox job sets it, so a collection bug that silently drops every `kvm` test
fails instead of passing green (pytest exits 5 when a marker selects nothing). The
`.github/actions/enable-kvm` composite action fails the job outright when `/dev/kvm` is absent or
stays unwritable, so no KVM job can go green having skipped the microvm suite.
`make guest-image` (or `bash scripts/build_guest_image.sh`) builds the guest tarball
`data-exec/guest-image/guest.tar` that `tests/runner/vm/test_transport_kvm.py` boots.

## Conformance

`tests/conformance/test_call_surface.py` (the per-call `Executor` protocol),
`tests/conformance/test_job_surface.py` (runner's `JobSurface` protocol over a local, a fake and a shimmed slurm-ssh transport) and
`tests/backend/services/runs/test_compute_contract.py` (the job surface behind `ComputeBackend`) run one assertion set
over several runtimes, so a gap in one shows up as a failure of a shared case. Four legs: the
in-process `unsafe-process` runtime; the `http` leg, an `ExecHostClient` over the exec-host app on
an in-process ASGI transport (`tests/support/fakes/exec_host.py`); the `microvm` leg, `kvm`-marked
and run in the KVM job; and the job-surface half against slurm-ssh, the shimmed `slurm` kind of the contract suite, which
runs in the plain unit suite. The transport itself is covered by
`tests/runner/transport_slurm_ssh/`, and the fake `ssh`/`rsync`/`srun` shim both use lives
in `tests/support/slurm_shim.py`. The integration-slurm job runs the black-box
`tests/integration -m "integration and slurm"` suite, the real-cluster check.

## Rules

`tests/structure` holds the rules that keep the suite shaped. Import-graph rules live in import-linter; the AST rules are here.

- Root conftest import-light (`test_conftests.py`): `tests/conftest.py` imports no `pypsa_app`, `pypsa`, `runner` or `knowledge` at module level, so `tests/runner`, `tests/recordstats` and `tests/integration` skip the app import.
- No test-module imports (`test_test_imports.py`): no test imports another `test_*` module or a `conftest`; shared pieces go in `tests/support` or a package-local `helpers.py`.
- No sleeps (`test_no_sleep.py`): no `sleep(` call in test code outside `tests/support`, except `asyncio.sleep(0)` and the files in its `EXEMPT` table, where elapsed time is the behavior under test. Wait with `tests.support.waiting` (`wait_for`, `async_wait_for`).
- Patch allowlist (`test_patch_allowlist.py`): a `pypsa_app.*`, `runner.*` or `recordstats.*` monkeypatch target must be a `BOUNDARY` stub or a `GRANDFATHERED` entry with its exact count. The counts only shrink.

## xdist

CI and `make check` run the unit suite under pytest-xdist (`-n auto --dist loadgroup`); `addopts`
carries no `-n`, so a single-test run stays serial. Every worker collects on its own, so
parametrize ids must be deterministic (no `uuid4()` in a param), and tests sharing one external
resource carry the same `pytest.mark.xdist_group` (the redis pub/sub tests are group `redis`; the
Postgres leg needs none, each worker has its own database).

Each worker builds every statistics fixture it touches, so a test taking `stats_fixtures` sits in
the group `stats-<fixture>` of the fixture it opens, through `group_of` in
`tests/recordstats/fixtures.py` (a param mark or a module `pytestmark`). xdist joins the names of
every group mark on a test into a group of its own, so a test carries exactly one; the
`tests/recordstats` and `tests/backend/services/charts` conftests fail collection otherwise.

Shared helpers live in the `tests/support/` package (`git`, `wait_for`, flow/agent/network
fixtures). Extend those instead of redefining per-file `_git`-style helpers.

## Stack suites

In CI the two stack suites share one stack boot: e2e runs first, then the integration suite, each
as its own step that runs whenever the stack came up, so a failure still names its suite.

**Map scenes.** The `maps` Playwright project (`e2e/maps/`) screenshots the deck.gl and maplibre map
against committed baselines (`*-maps-linux.png` beside each spec), proving the engine really draws
the network and not a blank frame. A scene waits for `[data-map-idle="true"]` on the map root, then
compares only the map element, with the basemap set to "none" so no tile host is involved. It runs
only through `make test-e2e-maps`, in the official Playwright image pinned to the version in
`e2e/package-lock.json` and forced to `linux/amd64` (swiftshader supplies WebGL2), so a baseline
made on an arm64 Mac matches the x86 CI runner. `make test-e2e` runs the `chromium` project only.
Regenerate against a running stack with `make test-e2e-maps MAPS_ARGS=--update-snapshots` and commit
the PNGs.

The integration suite runs in two shapes:

- **unsafe-process**, on a host without `/dev/kvm`: tool calls and workflow runs execute directly
  in the containers, and the tests taking the `sandboxed_stack` fixture (in `test_agent_tools.py`
  and `test_microvm_runs.py`, each of which also has "any stack" tests running in both shapes) skip.
- **sandboxed**, on a KVM host: the stack comes up under `microvm` and the `sandboxed_stack` tests
  run for real. `PYPSA_APP_TEST_REQUIRE_SANDBOX=1` fails those tests instead of skipping them when
  the fixture finds the stack isn't sandboxed; the KVM job sets it, so a regression fails loudly
  instead of quietly skipping back to green.

The base stack runs five services (`api`, `worker`, `exec-host`, `postgres`, `redis`); the worker runs
the assistant's turns. The stack's assistant talks to a scripted fake model (`tests/support/fakes/fakellm.py`, service
`fakellm`) instead of a real provider, a service of `compose/compose.test.yaml`, which runs it on the `pypsa-app:dev` image and so
sits on the dev overlay. The `Makefile`'s `COMPOSE_STACK` always adds that file; `COMPOSE` (the
dev stack) never does. In-process tests patch `build_model` through `tests/support/agent_llm.patch_build_model`, and stack tests use `fakellm`. Unit tests seed `AgentModel` rows (`seed_agent_models`) rather than fetch `/models`, and only the settings-route tests fake that endpoint (`stub_llm_endpoint`).

**A second stack.** `COMPOSE_PROJECT_NAME=x APP_PORT=18000 DEX_PORT=15556 make test-stack-up`
boots a stack beside a running default one. The OIDC suite only passes on the default port 8000,
because the dex config pins it.

**Slurm.** The `slurm-ssh` compute backend has its own opt-in stack shape:
`STACK=slurm make test-stack-up` adds a single-node slurmctld/slurmd/slurmdbd fixture cluster
(`tests/integration/fixtures/slurm/`) alongside the base local backend, and
`STACK=slurm make test-integration` runs only the `pytest.mark.slurm` tests
(`-m "integration and slurm"`). `PYPSA_APP_TEST_REQUIRE_SLURM=1` turns the `slurm_backend_id`
fixture's skip into a failure when the stack was booted without `STACK=slurm`; the Slurm CI job
sets it. The fixture account ships no pixi and a `slurm` Snakemake profile, so the suite covers
the bootstrap from nothing. The stack carries Garage. The site step speaks plain http only to a loopback hub host, and the
stack's `BASE_URL` is `localhost:<APP_PORT>`, so the fixture's entrypoint forwards that loopback port to
the api, while Garage resolves by its service name. The suite therefore runs the bucket path:
materialise, propose and deliver, with the run's snapshot read back through the store API.

**Bootstrap credentials.** Both stack suites create the first admin through
`POST /api/v1/auth/setup`, which succeeds exactly once per database; whichever suite runs second
falls through to `/auth/login`. Both read the credentials from `tests/fixtures/stack_user.json`
(`BOOTSTRAP_USER` in `tests/integration/helpers.py`, `E2E_USER` in `e2e/helpers/api.ts`), so there is
one place to change them.

**Fixture workflow.** Runs are exercised against a fixture Snakemake workflow in
`tests/integration/fixtures/workflow/`. `scripts/build_fixture_repo.sh` packs it into a bare repo
under `data/fixture-repo/`, which the `gitserver` container in `compose/compose.test.yaml` serves
over dumb HTTP as `http://gitserver/workflow.git`: a real git URL the app's http(s)-only workflow
check accepts, so production code carries no test-only seam. The fixture ships a committed
`pixi.lock`, so runs install the conda env from it instead of paying a full solve. The script
rebuilds only the inner `workflow.git`, never `data/fixture-repo/` itself, so the `gitserver` bind
mount stays valid and a rebuild goes live with no container restart. `make test-stack-up` re-runs
it, safely, once the stack is already up.

**Re-runnable.** Both stack suites run against a stack that is never reset: unique names
everywhere, no assertions on list length or emptiness.

## Benchmarks

Timed cases over the record read path: opening a record, rendering charts and
statistics, and netCDF export. They live in `tests/benchmarks`, carry the
`benchmark` marker, and run outside plain `pytest` and `make check`.

Every case runs against two records: `scale`, the 8760-snapshot full-year
hourly network (built into the gitignored `.pytest_cache/d/statistics-scale` on
first use, which takes minutes), and `small`, `tests/fixtures/networks/eur_mini.nc`.
A case id is `<area>.<what>.<scale|small>`. Each case does one untimed warmup
call, then times `repeat` calls (20 for the open cases and, at `small`, the
renders and routes; 5 at `scale` for renders and routes; 3 at `scale` and 10 at
`small` for export; 50 for cache hits). With fewer than 20 samples the p95 is
the maximum.

| ids | measures |
|---|---|
| `open.miss.*` | `open_record(path)` entered and left with the record cache cleared before each call: a cold open that builds `RecordViews` and closes it again |
| `open.hit.*` | the same on a warm cache: a cursor off the shared views |
| `open.first_views.*` | a cold `open_record` plus a count over the first static view and the first output view, the first work any statistic does (it builds those views lazily) |
| `map.geo.*` | `network_map(path, None)`: the geo response of a warm record |
| `map.values.static.*` | `network_source_values` for `s:optimal_capacity` on the `bus` target, no step |
| `map.values.stepped.*` | the same for `s:energy_balance` with `step="W"` |
| `render.<case>.*` | one `render_cached` miss per `BENCH_CASES` entry (`tests/benchmarks/chart_cases.py`: every chart source and form but the attribute heatmap), chart LRU cleared before each call |
| `multi.statistics_bar.<k>.*` | the `statistics_bar` render over k networks (k = 1, 2, 4, 8), LRU cleared each call |
| `multi.facet_network.<k>.*` | the same query as a `stacked_bar` with `facet="network"` over k networks (k = 2, 4, 8; one network has nothing to facet by), LRU cleared each call; same budget as `multi.statistics_bar.<k>.*`, being the same compute plus a compiler pass |
| `multi.compute.<k>.*` | `compute_statistics` alone on the same query, no chart on top |
| `cache.hit.*` | a repeat `render_cached` served by the chart LRU |
| `export.nc.*` | `export_netcdf` of the record |

A faceted render computes statistics once for all its networks: the panels fan
out from one frame, not from one request each. A non-timed test spies
`compute_statistics` and asserts a 4-network facet calls it exactly once.

`cache.redis_hit.*` also exists but only runs when the real redis leg is on, so
it has no budget. The k-network cases reuse one record path k times, so the
operating system's page cache serves every network after the first: they
measure k times the CPU work and not k times the disk reads, which is
optimistic for k distinct networks.

**Running.** `make bench` runs each module serially in its own
`uv run --no-sync pytest -m benchmark <module> -v` process. Never add `-n`:
parallel workers skew the timings. A full run takes 70 to 90 minutes, nearly
all of it export at scale.

**Results.** The per-case table prints at the end of each module's run, and
every run merges its cases into `.pytest_cache/d/benchmarks/results.json`,
replacing the entries it re-measured; `make bench` clears the file first. The
nightly workflow uploads it as the `benchmark-results` artifact.

**Budgets.** `BUDGETS[case] = max(0.02, 3 x p95)`, where p95 is the higher of
two measuring passes, rounded up to two significant figures (35 for 34.59,
0.027 for 0.0264). A case without a budget is measured and never fails. The
budgets are literals in `tests/benchmarks/budgets.py`, whose docstring gives
the rationale, and `tests/backend/services/charts/test_bench_budgets.py` fails
when a case id exported by a benchmark module has no budget or a budget names
a case that no longer exists.

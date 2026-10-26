# Testing

Four suites, only the first two of which `make check` runs:

| Suite | Where | Needs |
|---|---|---|
| Backend unit/in-process | `tests/` | nothing (sqlite; postgres too when `TEST_POSTGRES_URL` is set, redis when `TEST_REDIS_URL` is set) |
| Frontend component | `frontend/app/src/**/*.test.tsx` | nothing |
| Black-box integration | `tests/integration/` | the compose stack (`make test-stack-up`); sandboxed on a KVM host, `unsafe-process` otherwise |
| Browser e2e | `e2e/` (Playwright, top-level: it tests the stack, not the frontend package) | the same stack |

With `TEST_POSTGRES_URL` set, the migration tests also run against Postgres; with
`TEST_REDIS_URL` set, the turn-log contract test also runs against Redis.

## Markers

`pyproject.toml` sets `addopts = "-m 'not integration and not eval and not scale and not
benchmark'"`, so a plain `uv run pytest` skips those four. A command-line `-m` replaces the default and re-selects one
(`pytest tests/integration -m integration`, `pytest tests/evals -m eval`).

| Marker | Meaning | Needs |
|---|---|---|
| `integration` | talks to the running compose stack | `make test-stack-up`; excluded by default |
| `eval` | runs a real model | `EVAL_MODEL_URL`; excluded by default |
| `kvm` | boots microVMs | `/dev/kvm` and a guest image |
| `knowledge` | reads the real zygon-knowledge submodule | the submodule fetched |
| `slurm` | needs the Slurm fixture container | a stack booted with `SLURM_STACK=1` |
| `scale` | statistics over a full-year hourly record | run by the Statistics scale job on pushes to main; excluded by default |
| `benchmark` | timed read-path cases with budgets | `make bench`, serial; excluded by default |

The integration marker is carried by the directory: `tests/integration/conftest.py` auto-marks
everything under it. The suite is strictly black-box: HTTP only, real auth endpoints, no app
imports, no DB access.

**Exec composition evals.** `tests/evals/test_exec_prompts.py` measures whether the model answers data
questions with an exec read. One mode: every tool is visible, the first data read must be `run_python` or
`run_shell`, no retired tool may be called, and
the graded `ANSWER:` line must match within three exec calls. Set `EVAL_REPEATS=n` to sample each case n
times. Each case prints `[eval] exec <case id> r<i>: pass=<bool> exec_calls=<n> failed_exec=<n>
tools=<ordered names>`. `tests/test_eval_exec_cases.py` runs each case's reference script against its truth
in the default suite, with no model.

**Jobs.** `tests/helpers/jobs.py::drain_jobs` runs claimed jobs in-process, the stand-in for the
worker loop; tests that enqueue a task or run call it instead of spawning a child. The jobs
contract test (`tests/test_jobs_contract.py`) runs the claim and job primitives on both
databases through `engine_db`: a `sqlite` leg and a `postgres` leg, which skips without `TEST_POSTGRES_URL`.
The worker seam for the assistant is in process too: `tests/test_worker_lifecycle.py` mounts the
agent routes on an app and runs a `Worker` with the `turn` and `cell_run` runners in the same
event loop, so a turn goes api route, job row, worker task, kept parts with no HTTP between them.

**KVM.** Sandbox tests carry `pytest.mark.kvm` and are gated in `tests/conftest.py`: skipped
without a usable `/dev/kvm` and a guest image, but `REQUIRE_KVM_TESTS=1` turns the skip into a
failure. The CI sandbox job sets it, so a collection bug that silently drops every `kvm` test
fails instead of passing green (pytest exits 5 when a marker selects nothing). The
`.github/actions/enable-kvm` composite action fails the job outright when `/dev/kvm` is absent or
stays unwritable, so no KVM job can go green having skipped the microvm suite.
`make guest-image` (or `bash scripts/build_guest_image.sh`) builds the guest tarball
`data-exec/guest-image/guest.tar` that `tests/runner/test_transport_microvm_kvm.py` boots.

## Conformance

`tests/conformance/test_call_surface.py` (the per-call `Executor` protocol) and
`tests/test_compute_contract.py` (the job surface behind `ComputeBackend`) run one assertion set
over several runtimes, so a gap in one shows up as a failure of a shared case. Four legs: the
in-process `unsafe-process` runtime; the `http` leg, an `ExecHostClient` over the exec-host app on
an in-process ASGI transport (`tests/helpers/exec_host_asgi.py`); the `microvm` leg, `kvm`-marked
and run in the KVM job; and the job-surface half against slurm-ssh, the shimmed `slurm` kind of the contract suite, which
runs in the plain unit suite. The integration-slurm job runs the black-box
`tests/integration -m "integration and slurm"` suite, the real-cluster check.

## xdist

CI and `make check` run the unit suite under pytest-xdist (`-n auto --dist loadgroup`); `addopts`
carries no `-n`, so a single-test run stays serial. Every worker collects on its own, so
parametrize ids must be deterministic (no `uuid4()` in a param), and tests sharing one external
resource carry the same `pytest.mark.xdist_group` (the `db_engine` fixture's postgres leg is group
`postgres`).

Shared helpers live in the `tests/helpers/` package (`git`, `wait_for`, flow/agent/network
fixtures). Extend those instead of redefining per-file `_git`-style helpers.

## Chart corpus

A set of diverse network records the chart sweep draws every plot over: pypsa-eur stages solved
and unsolved, a full hourly year, a half-hourly GB market day, PyPSA-Earth runs outside Europe, a
multi-period synthetic, a single-bus floor. `tests/corpus/manifest.yaml` is the only list of them; each entry names a
slug, an origin (a repo-relative or `~` local file, a download with its sha256, or a builder
callable), the licence, and the `stresses` it is in the corpus to exercise, a closed vocabulary
in `tests/corpus/manifest.py` that `tests/corpus/test_manifest.py` enforces.

`make chart-corpus` (`scripts/build_chart_corpus.py`) builds `data/chart-corpus/<slug>.record`
through `kernel.record.convert_to_record`, so each record carries the app's conversion stamp, and
skips a record whose source is unchanged. A local source this machine lacks (the user's private
runs) is skipped, never an error; `--only <slug>`, `--force`, `--dry-run` and `--skip-large` narrow
a run. The target passes `--skip-large`: the hourly-year entry's conversion was OOM-killed under
a 12 GB scope, so build it on purpose, on a machine with the memory, with
`systemd-run --user --scope -p MemoryMax=<n>G uv run python scripts/build_chart_corpus.py --only
eur-scale-8760 --out data/chart-corpus`. A file the record door refuses as written (undeclared
carriers, one custom attribute under
two dtypes) is repaired into a copy under `data/chart-corpus/.sources/<slug>/` and converted from
there, and the final table says so. The Zenodo entry is a RAR archive: install `bsdtar`, `unrar`
or `7z`, or run the script under `uv run --with unrar-cffi`.

Tests take the corpus through the session fixture `corpus_store` (`tests/corpus/store.py`):
`get(slug)` skips with "corpus record <slug> not built: make chart-corpus" when the record is
absent, or fails when `CHART_CORPUS_REQUIRED=1`; `CHART_CORPUS_DIR` points it elsewhere. The
output is gitignored and CI never builds it.

## Chart sweep

`make chart-sweep` draws every `SweepCase` of `tests/charts/gallery_cases.py` (single-network,
record-agnostic queries: the sankey, cost treemap, capacity map, conversion graph and four
statistics forms) over every record of the chart corpus into one contact sheet per case,
`data/chart-sweep/index.html` (gitignored): one section per case, one row per corpus record with
a caption of the record's profile (solved, buses, bus carriers, sectors, snapshots, periods) and
the chart in light and dark. A source's refusal (`ChartRenderError`, any `DomainError`) is a row
showing the error text, not a failure, so the sheet is the review unit for how a plot behaves
across the corpus. `test_sweep_case_renders` in `tests/charts/test_gallery.py` is the writer
(`<case>--<slug>.json` under `CHART_GALLERY_DIR`); `gallery.render.ts`, the same renderer as
`make chart-gallery`, draws the sheet when any doc carries a `slug`. The corpus root is
`CHART_CORPUS_DIR` (default `data/chart-corpus`); the target sets `CHART_CORPUS_REQUIRED=1` so a
record that is not built fails instead of skipping. In a plain `pytest` run (CI included) the
sweep rows skip when the corpus is absent; collection reads only `tests/corpus/manifest.yaml`.

The same target draws the **catalogue sweep**: every plot of `services/charts/catalogue.py` (the
thirteen result plots of #412, numbered sections ahead of the generic cases) over every corpus
record, with the definition chosen from the record's profile. `test_sweep_catalogue_renders`
writes `<plot slug>--<slug>.json` carrying `plot` (`number`, `name`), the record's full
`profile`, the `definition`, and exactly one of `spec` (drawn), `skipped` (the reason the plot
does not apply to that record, a grey row) or `error` (a refusal of the source, a red row). A red
row is a bug to look at; a grey one is the catalogue's decision.

The **comparison sweep** (`tests/charts/test_compare_sweep.py`) draws every plot of
`services/charts/comparisons.py` (C1 to C17, sheet sections numbered from 101) over scenario
sets: the synthetic sector network solved at ten CO2 prices (`synthetic-10`, and two of them as
`synthetic-2`), the same network as a 2030-2050 pathway (`pathway-3`), and pairs and groups of
corpus records. `CHART_SWEEP_COMPARE_SETS` names a YAML file of further sets, `name: [record
paths]`, read in place (a real run's scenario records, say); each set is a sheet row
`set-<name>`. The synthetic sets come from `tests/statistics/scenarios.py` through the
`scenarios` and `horizons` fixtures.

Maps (the capacity map) take their OSM context from the app's pinned tile build, cached under
`CHART_SWEEP_TILES` (the target's default is the app's own tile cache,
`~/.local/share/pypsa-app/cache/osm-tiles/<build>`); a tile missing there is fetched once.
Without the variable the sweep's maps stand on bare land, as every other test's do.

## Stack suites

In CI the two stack suites share one stack boot: e2e runs first, then the integration suite, each
as its own step that runs whenever the stack came up, so a failure still names its suite.

The integration suite runs in two shapes:

- **unsafe-process**, on a host without `/dev/kvm`: tool calls and workflow runs execute directly
  in the containers, and the tests taking the `sandboxed_stack` fixture (in `test_agent_tools.py`
  and `test_microvm_runs.py`, each of which also has "any stack" tests running in both shapes) skip.
- **sandboxed**, on a KVM host: the stack comes up under `microvm` and the `sandboxed_stack` tests
  run for real. `PYPSA_APP_TEST_REQUIRE_SANDBOX=1` fails those tests instead of skipping them when
  the fixture finds the stack isn't sandboxed; the KVM job sets it, so a regression fails loudly
  instead of quietly skipping back to green.

The base stack runs five services (`api`, `worker`, `exec-host`, `postgres`, `redis`); the worker runs
the assistant's turns. The stack's assistant talks to a scripted fake model (`tests/helpers/fakellm.py`, service
`fakellm`) instead of a real provider, wired in by the `compose/compose.fakellm.yaml` overlay. The
`Makefile`'s `COMPOSE_TEST` and `COMPOSE_ISO` always add it; `COMPOSE` (the dev stack) and the
preview stacks never do.

**Slurm.** The `slurm-ssh` compute backend has its own opt-in stack shape:
`SLURM_STACK=1 make test-stack-up` adds a single-node slurmctld/slurmd/slurmdbd fixture cluster
(`tests/integration/fixtures/slurm/`) alongside the base local backend, and
`make test-integration-slurm` runs only the `pytest.mark.slurm` tests
(`-m "integration and slurm"`). `PYPSA_APP_TEST_REQUIRE_SLURM=1` turns the `slurm_backend_id`
fixture's skip into a failure when the stack was booted without `SLURM_STACK=1`; the Slurm CI job
sets it. The fixture account ships no pixi and a `slurm` Snakemake profile, so the suite covers
the bootstrap from nothing.

**Bootstrap credentials.** Both stack suites create the first admin through
`POST /api/v1/auth/setup`, which succeeds exactly once per database; whichever suite runs second
falls through to `/auth/login`. So `BOOTSTRAP_USER` in `tests/integration/conftest.py` and
`E2E_USER` in `e2e/helpers/api.ts` must hold identical credentials. Changing one without the other
breaks the other suite on a warm stack, and CI, where the integration suite runs second on the e2e
suite's stack, catches it on every PR.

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

**Benchmarks.** The read-path benchmarks (`tests/benchmarks`, marker `benchmark`, outside
`make check`) run serially through `make bench`; budgets, baseline and the record-handle-cache
decision live in [benchmarks.md](benchmarks.md).

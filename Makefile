# KVM_GID is the host's /dev/kvm group id, empty when there is no device (e.g.
# this Mac) or `stat` isn't the GNU flavour that understands `-c`. Either way an
# empty value is the correct "no KVM here" answer, so this is deliberately not
# hardened further. Only probed when nothing already set KVM_GID, so an
# environment or command-line value always wins - including forcing the
# overlay off on a KVM host with `KVM_GID= make dev`. Exported so docker
# compose (invoked below) can interpolate it for compose.microvm.yaml.
ifeq ($(origin KVM_GID),undefined)
KVM_GID := $(shell test -e /dev/kvm && stat -c %g /dev/kvm 2>/dev/null)
endif
export KVM_GID

# The KVM overlay, picked up only when KVM_GID is non-empty.
MICROVM_OVERLAY := $(if $(KVM_GID),-f compose/compose.microvm.yaml,)

# Depend on the guest image tarball only on a KVM host; elsewhere the overlay
# isn't in play and nothing needs it.
GUEST_IMAGE_DEP := $(if $(KVM_GID),guest-image,)

# A gitignored compose/compose.local.yaml, when present, is layered onto the dev
# stack only (e.g. to bind-mount a sibling knowledge checkout over the submodule).
COMPOSE := docker compose -f compose/compose.yaml $(if $(wildcard compose/compose.local.yaml),-f compose/compose.local.yaml) $(MICROVM_OVERLAY) --env-file compose/.env.local

# The Slurm fixture cluster overlay, opt-in since it needs `privileged: true`
# and is only exercised by the slurm-ssh backend's own tests. Folded into the
# test stacks only, never the dev stack. A plain teardown (without the knob)
# still removes it, via test-stack-down's --remove-orphans.
SLURM_OVERLAY := $(if $(SLURM_STACK),-f compose/compose.slurm.yaml,)
SLURM_DEP := $(if $(SLURM_STACK),slurm-fixture,)

# The same stack plus the fixture git server, the test-only env overrides and
# the scripted fake model (compose.fakellm.yaml) that lets the integration
# suite drive an assistant turn without a real provider key.
COMPOSE_TEST := docker compose -f compose/compose.yaml -f compose/compose.test.yaml -f compose/compose.fakellm.yaml $(MICROVM_OVERLAY) $(SLURM_OVERLAY) --env-file compose/.env.local

# The test stack isolated for side-by-side runs: reset container names, publish
# only the API on $$APP_PORT. jarvis-dev headless runs set COMPOSE_PROJECT_NAME
# and APP_PORT per run so two coexist on one host.
COMPOSE_ISO := docker compose -f compose/compose.yaml -f compose/compose.test.yaml -f compose/compose.fakellm.yaml -f compose/compose.headless.yaml $(MICROVM_OVERLAY) $(SLURM_OVERLAY) --env-file compose/.env.local

# Follows every service into .compose.log (truncated each time). Disowned so
# closing the terminal does not stop it.
FOLLOW = nohup $(COMPOSE) logs -f > .compose.log 2>&1 & echo "logs -> .compose.log"

# Rebuilds the bind-mounted frontend on every save, into .vite.log. Disowned, so
# after one `make dev` frontend edits are live (hard-refresh); backend uses --reload.
WATCH = cd frontend/app && nohup npx vite build --watch > ../../.vite.log 2>&1 & echo "frontend watch -> .vite.log"

.PHONY: dev scenarios knowledge check check-compose migration down logs test-stack-up test-stack-up-isolated test-stack-down test-stack-down-isolated test-integration test-integration-slurm test-e2e guest-image slurm-fixture chart-gallery chart-corpus chart-sweep bench

# Regenerate the single squashed Alembic revision, bumping its id. Deletes the
# current revision and autogenerates a fresh one from the models, then applies
# it to a throwaway database to prove it upgrades cleanly. Recreate any existing
# database afterwards: the bumped id makes an old one refuse to boot.
migration:
	uv run python scripts/regenerate_migration.py

# The assistant's knowledge base ships inside the image from the submodule, and
# the Dockerfile refuses to build without it. Needs read access to
# lkslab/zygon-knowledge; a no-op once initialised.
knowledge:
	git submodule update --init src/pypsa_app/knowledge

# One command: start the stack (backend --reload) and a frontend watcher. --wait
# blocks until every healthcheck passes, so this returns only once the app is up.
# Edits to either are then live (hard-refresh the browser for frontend). Fast build
# only (no tsc/vitest); `make check` gates commits.
# setuptools_scm reads git on the host (worktree-safe) and the version is passed
# into the image build, so the container never needs .git.
SCM_VERSION = uv run --quiet --with setuptools-scm --no-project python -c 'from setuptools_scm import get_version; print(get_version())'

dev: knowledge $(GUEST_IMAGE_DEP)
	cd frontend/app && [ -d node_modules ] || npm ci
	cd frontend/app && npx vite build
	PYPSA_APP_VERSION="$$($(SCM_VERSION))" $(COMPOSE) up -d --build --wait
	@$(FOLLOW)
	@$(WATCH)

# Every check the repo has, run before committing, ordered fastest-to-fail first.
# One `uv sync` up front, then `--no-sync`, so all three Python steps share one
# environment. pre-commit is the lint gate, matching CI's Pre-commit + Mypy job,
# and includes the lint-imports hook that enforces [tool.importlinter] in
# pyproject.toml. pytest keeps the stack-dependent suites out via the marker in
# pyproject.toml.
# design-lint.sh runs before the frontend lint step since it is the fastest
# frontend check (grep, no toolchain).
check:
	uv sync --extra dev --extra server
	uv run --no-sync pre-commit run --all-files
	uv run --no-sync mypy
	uv run --no-sync pytest -n auto --dist loadgroup
	bash scripts/design-lint.sh
	bash scripts/design-lint-config.sh
	cd frontend/app && npm run lint
	cd frontend/app && npm run build

# Every recorded development scenario (scenarios/README.md) as one project
# each, in a fresh data dir, on the usual port. Pristine on every start.
scenarios:
	uv run pypsa-app --scenario all

# Read-path benchmarks, serial on purpose (never `-n`), parallel workers would skew the timings.
# One process per module: the scale export peaks at ~46 GB on top of what earlier modules hold.
bench:
	rm -f .pytest_cache/d/benchmarks/results.json
	rc=0; for m in tests/benchmarks/test_*.py; do uv run pytest -m benchmark "$$m" -v || rc=1; done; exit $$rc

# Renders every gallery case (tests/charts/gallery_cases.py) to light and dark SVGs
# plus an index.html under data/chart-gallery/ (gitignored). Not part of `check`.
chart-gallery:
	rm -rf data/chart-gallery
	CHART_GALLERY_DIR=$(CURDIR)/data/chart-gallery/specs uv run pytest tests/charts/test_gallery.py -q -k "not sweep"
	cd frontend/app && GALLERY_IN=$(CURDIR)/data/chart-gallery/specs GALLERY_OUT=$(CURDIR)/data/chart-gallery npm run gallery
	@echo "open data/chart-gallery/index.html"

# Builds one record per entry of tests/corpus/manifest.yaml under
# data/chart-corpus/ (gitignored), the networks the chart sweep draws over.
# Idempotent: a record whose source is unchanged is skipped; sources this
# machine lacks are skipped too. Entries marked `large` (the hourly year, whose
# conversion needs more memory than a desktop has to spare) are left out; build
# one on purpose with `--only <slug>` under a memory scope, see docs/testing.md.
chart-corpus:
	uv run python scripts/build_chart_corpus.py --skip-large --out $(CURDIR)/data/chart-corpus

# Draws every sweep case (SWEEP_CASES) over every record of the chart corpus
# (tests/corpus/manifest.yaml, built by `make chart-corpus` under
# CHART_CORPUS_DIR) into one contact sheet per case under data/chart-sweep/
# (gitignored). A refusal is a row of the sheet; a missing record fails it.
# The maps take their OSM context from the pinned tile build, cached in
# CHART_SWEEP_TILES (empty draws them on bare land, offline). The comparison
# plots run over scenario sets (tests/charts/test_compare_sweep.py), plus the
# real runs a YAML of `name: [record paths]` in CHART_SWEEP_COMPARE_SETS names.
CHART_CORPUS_DIR ?= $(CURDIR)/data/chart-corpus
CHART_SWEEP_TILES ?= $(HOME)/.local/share/pypsa-app/cache/osm-tiles/20261004_113936_pt
CHART_SWEEP_COMPARE_SETS ?=
chart-sweep:
	rm -rf data/chart-sweep
	CHART_CORPUS_DIR=$(CHART_CORPUS_DIR) CHART_CORPUS_REQUIRED=1 CHART_SWEEP_TILES=$(CHART_SWEEP_TILES) CHART_SWEEP_COMPARE_SETS=$(CHART_SWEEP_COMPARE_SETS) CHART_GALLERY_DIR=$(CURDIR)/data/chart-sweep/specs uv run pytest tests/charts/test_gallery.py tests/charts/test_compare_sweep.py -q -k sweep
	cd frontend/app && GALLERY_IN=$(CURDIR)/data/chart-sweep/specs GALLERY_OUT=$(CURDIR)/data/chart-sweep npm run gallery
	@echo "open data/chart-sweep/index.html"

# Docker-only, so kept out of `check`, which stays Docker-free.
check-compose:
	bash scripts/check_compose.sh

# Builds the one microVM guest image and saves it as
# data-exec/guest-image/guest.tar (settings load it at boot, or point at a
# registry reference instead). It lives outside data/, which the api and worker
# mount whole, so only the exec-host sees it. Every VM the exec-host boots shares
# it. A prerequisite
# of dev/test-stack-up on a KVM host, so this needs the script's own
# staleness check first. Without it, every invocation would rebuild and
# re-export the multi-GB tarball even when it already reflects the current
# Dockerfile and pinned tool lock.
guest-image:
	bash scripts/build_guest_image.sh --check || bash scripts/build_guest_image.sh

# Generates the Slurm fixture cluster's SSH key material into
# data/slurm-fixture/ (idempotent; see the script). A prerequisite of
# test-stack-up/-isolated only when SLURM_STACK is set.
slurm-fixture:
	bash scripts/build_slurm_fixture.sh

# Stops the stack and the disowned frontend watcher.
down:
	$(COMPOSE) down
	@pkill -f 'vite build --watch' 2>/dev/null || true

logs:
	@tail -f .compose.log

# Boots the stack the integration and e2e suites run against: `dev` without the
# log follower and frontend watcher, plus the fixture workflow repo the gitserver
# container serves.
test-stack-up: knowledge $(GUEST_IMAGE_DEP) $(SLURM_DEP)
	scripts/build_fixture_repo.sh
	cd frontend/app && [ -d node_modules ] || npm ci
	cd frontend/app && npx vite build
	PYPSA_APP_VERSION="$$($(SCM_VERSION))" $(COMPOSE_TEST) up -d --build --wait

# Same stack, isolated for concurrent runs (see COMPOSE_ISO). The caller sets
# COMPOSE_PROJECT_NAME and APP_PORT; the API lands on 127.0.0.1:$$APP_PORT.
test-stack-up-isolated: knowledge $(GUEST_IMAGE_DEP) $(SLURM_DEP)
	scripts/build_fixture_repo.sh
	cd frontend/app && [ -d node_modules ] || npm ci
	cd frontend/app && npx vite build
	PYPSA_APP_VERSION="$$($(SCM_VERSION))" $(COMPOSE_ISO) up -d --build --wait

# -v so the next boot starts from an empty database. --remove-orphans so a
# plain teardown after a SLURM_STACK=1 boot also removes the slurm container:
# the knob isn't part of this render, so without it "down" leaves the
# privileged, restart: unless-stopped container running.
test-stack-down:
	$(COMPOSE_TEST) down -v --remove-orphans

# Tears down the isolated stack by its COMPOSE_PROJECT_NAME. Same
# --remove-orphans reasoning as test-stack-down.
test-stack-down-isolated:
	$(COMPOSE_ISO) down -v --remove-orphans

# The black-box suite against the stack `test-stack-up` boots. `-m integration`
# on the command line overrides the ini's `-m 'not integration'`, which is what
# keeps these out of a plain `uv run pytest`.
test-integration:
	uv run --extra dev --extra server pytest tests/integration -m integration -v

# The slurm-ssh backend's own tests, against a stack booted with SLURM_STACK=1.
# pytest exits 5 when a marker selects nothing, so a stack booted without the
# fixture (the marker selecting no test) fails this job instead of passing green.
test-integration-slurm:
	uv run --extra dev --extra server pytest tests/integration -m "integration and slurm" -v

# The browser journeys against the stack `test-stack-up` boots. Run that first.
# No `--with-deps`, since it shells out to `sudo apt-get` and would prompt for a
# password here. CI installs the OS deps in its own step.
test-e2e:
	cd e2e && npm ci && npx playwright install chromium && npx playwright test

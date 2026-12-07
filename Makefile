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

# A /dev/kvm owned by group 0 would put the VM user in root's group. Refused only for the
# goals that boot a stack (nothing else depends on them), so lint, test, down and the
# render-only compose-config and check-compose still work.
ifeq ($(KVM_GID),0)
ifneq ($(filter dev test-stack-up,$(MAKECMDGOALS)),)
$(error /dev/kvm is owned by group 0 (root) on the host; refusing to add the VM user to root rather than run the VM as root-privileged. Fix the host so /dev/kvm belongs to a dedicated group, e.g. the udev rule: KERNEL=="kvm", GROUP="kvm", MODE="0660")
endif
endif

# Depend on the guest image tarball only on a KVM host; elsewhere the overlay
# isn't in play and nothing needs it.
GUEST_IMAGE_DEP := $(if $(KVM_GID),guest-image,)

# Test stack flavour: test (default) or slurm.
STACK ?= test
$(if $(filter-out test slurm,$(STACK)),$(error STACK must be test or slurm))
SLURM_OVERLAY := $(if $(filter slurm,$(STACK)),-f compose/compose.slurm.yaml,)
STACK_DEP := $(if $(filter slurm,$(STACK)),slurm-fixture,)

# Shape that compose-config renders: dev (default), prod or test.
SHAPE ?= dev
$(if $(filter-out prod dev test,$(SHAPE)),$(error SHAPE must be prod, dev or test))

# Shapes stack in this order, microvm before dev so the dev guest tarball wins VM_IMAGE:
#   prod: compose.yaml [+ microvm]            the self-host deployment shape
#   dev:  prod + compose.dev.yaml             `make dev`, builds pypsa-app:dev
#   test: dev + compose.test.yaml [+ slurm]   test-stack-*, never the dev stack
COMPOSE_PROD := docker compose -f compose/compose.yaml $(MICROVM_OVERLAY)
COMPOSE := $(COMPOSE_PROD) --env-file compose/.env --env-file compose/dev.env -f compose/compose.dev.yaml
COMPOSE_STACK := $(COMPOSE) -f compose/compose.test.yaml $(SLURM_OVERLAY)
COMPOSE_SHAPE := $(if $(filter prod,$(SHAPE)),$(COMPOSE_PROD),$(if $(filter test,$(SHAPE)),$(COMPOSE_STACK),$(COMPOSE)))

# Follows every service into .compose.log (truncated each time). Disowned so
# closing the terminal does not stop it.
FOLLOW = nohup $(COMPOSE) logs -f > .compose.log 2>&1 & echo "logs -> .compose.log"

# Rebuilds the bind-mounted frontend on every save, into .vite.log. Disowned, so
# after one `make dev` frontend edits are live (hard-refresh); backend uses --reload.
WATCH = cd frontend/app && nohup npx vite build --watch > ../../.vite.log 2>&1 & echo "frontend watch -> .vite.log"

.PHONY: sync lint typecheck test test-slow test-scale test-frontend test-e2e test-e2e-maps test-stack-up test-stack-down test-stack-logs test-integration dev local deps check check-compose compose-config migration down logs guest-image slurm-fixture chart-gallery bench

.NOTPARALLEL:

# Append an Alembic revision for the ORM diff, chained onto the head, then apply,
# verify and step it back on a throwaway database. Never rewrites a revision.
# Usage: make migration m="add foo"
migration:
	uv run --no-sync python tools/new_migration.py --message "$(m)"

# uv supplies a Python with tomllib, which the host python3 may lack.
FETCH_PINS = uv run --quiet --no-project python scripts/fetch_pins.py

deps:
	$(FETCH_PINS)

# One command: start the stack (backend --reload) and a frontend watcher. --wait
# blocks until every healthcheck passes, so this returns only once the app is up.
# Edits to either are then live (hard-refresh the browser for frontend). Fast build
# only (no tsc/vitest); `make check` gates commits.
# setuptools_scm reads git on the host (worktree-safe) and the version is passed
# into the image build, so the container never needs .git.
SCM_VERSION = uv run --quiet --with setuptools-scm --no-project python -c 'from setuptools_scm import get_version; print(get_version())'

dev: $(GUEST_IMAGE_DEP)
	mkdir -p data/projects data-exec/guest-image data-exec/runner
	cd frontend/app && [ -d node_modules ] || npm ci
	cd frontend/app && npx vite build
	PYPSA_APP_VERSION="$$($(SCM_VERSION))" $(COMPOSE) up -d --build --wait
	@$(FOLLOW)
	@$(WATCH)

# The no-Docker loop for assistant and context work: the app with reload on
# SQLite in LOCAL_DATA_DIR, plus the vite dev server proxying /api to it.
# Ctrl-C stops both. MODE=local wins over a server-mode .env.
LOCAL_DATA_DIR ?= .local-data

local: sync
	cd frontend/app && [ -d node_modules ] || npm ci
	trap 'kill 0' EXIT INT TERM; \
	MODE=local uv run --no-sync pypsa-app --reload --no-browser --data-dir $(LOCAL_DATA_DIR) & \
	cd frontend/app && npx vite --open

PYTEST_ARGS ?=
VITEST_ARGS ?=

sync:
	uv sync --locked --extra dev --extra server --extra policy

lint:
	cd frontend/app && { [ -d node_modules ] || npm ci; }
	uv run --no-sync pre-commit run --all-files --show-diff-on-failure

typecheck:
	uv run --no-sync mypy
	cd frontend/app && { [ -d node_modules ] || npm ci; } && npx tsc -b

# Later flags win, so `PYTEST_ARGS="-n 0"` runs in-process.
test:
	uv run --no-sync pytest -n auto --dist loadgroup $(PYTEST_ARGS)

test-slow:
	uv run --no-sync pytest -m slow -n auto --dist loadgroup $(PYTEST_ARGS)

test-scale:
	uv run --no-sync pytest -m scale -v --durations=0 $(PYTEST_ARGS)

# VITEST_ARGS reaches vitest, e.g. `VITEST_ARGS="--maxWorkers=2"` caps the fork pool.
test-frontend:
	cd frontend/app && { [ -d node_modules ] || npm ci; }
	cd frontend/app && npm run test:coverage -- $(VITEST_ARGS)
	cd frontend/app && npx vite build

# Fastest-to-fail first. Needs Docker for check-compose.
check: sync lint typecheck test test-frontend check-compose

# Read-path benchmarks, serial on purpose (never `-n`), parallel workers would skew the timings.
# One process per module: the scale export peaks at ~46 GB on top of what earlier modules hold.
bench:
	rm -f .pytest_cache/d/benchmarks/results.json
	rc=0; for m in tests/benchmarks/test_*.py; do uv run --no-sync pytest -m benchmark "$$m" -v || rc=1; done; exit $$rc

# Rewrites the committed gallery payload fixtures, then renders them to gitignored SVGs under data/chart-gallery/.
chart-gallery:
	rm -rf data/chart-gallery
	UPDATE_GALLERY=1 uv run --no-sync pytest tests/backend/services/charts/test_gallery.py -q
	cd frontend/app && GALLERY_OUT=$(CURDIR)/data/chart-gallery npm run gallery
	@echo "open data/chart-gallery/index.html"

# Prints the compose config for SHAPE and STACK as JSON.
# The production file requires the operator's bucket, so the render supplies placeholders.
# Dev and test load the dev Garage from compose/dev.env, so only prod needs placeholders.
compose-config:
	@$(if $(filter prod,$(SHAPE)),STORE_BUCKET_ENDPOINT=http://bucket.invalid STORE_BUCKET_NAME=bucket \
	STORE_BUCKET_ACCESS_KEY_ID=key STORE_BUCKET_SECRET_ACCESS_KEY=secret )\
	$(COMPOSE_SHAPE) config --format json

# Runs every shape, with and without the microvm overlay, through the checker.
check-compose:
	@set -e; tmp=$$(mktemp); trap 'rm -f "$$tmp"' EXIT; \
	for shape in "SHAPE=prod" "SHAPE=dev" "SHAPE=test STACK=test" "SHAPE=test STACK=slurm"; do \
	  for kvm in 0 ""; do \
	    $(MAKE) --no-print-directory compose-config $$shape KVM_GID=$$kvm > "$$tmp"; \
	    python3 -I tools/check_compose.py "$$tmp"; \
	    echo "OK: $$shape KVM_GID=$$kvm"; \
	  done; \
	done

# --check skips the multi-GB rebuild when the tarball is newer than its inputs.
guest-image:
	bash scripts/build_guest_image.sh --check || bash scripts/build_guest_image.sh

# Generates the Slurm fixture cluster's SSH keys (idempotent).
slurm-fixture:
	bash scripts/build_slurm_fixture.sh

# Stops the stack and the disowned frontend watcher.
down:
	$(COMPOSE) down
	@pkill -f 'vite build --watch' 2>/dev/null || true

logs:
	@tail -f .compose.log

# A second stack beside a running one: set COMPOSE_PROJECT_NAME, APP_PORT and DEX_PORT.
test-stack-up: $(GUEST_IMAGE_DEP) $(STACK_DEP)
	mkdir -p data/projects data-exec/guest-image data-exec/runner
	scripts/build_fixture_repo.sh
	cd frontend/app && { [ -d node_modules ] || npm ci; }
	cd frontend/app && npx vite build
	PYPSA_APP_VERSION="$$($(SCM_VERSION))" $(COMPOSE_STACK) up -d --build --wait

# --remove-orphans also removes the slurm container whatever STACK this render used.
test-stack-down:
	$(COMPOSE_STACK) down -v --remove-orphans

# LOG_TAIL=all for the whole log, as CI saves it.
LOG_TAIL ?= 300
test-stack-logs:
	$(COMPOSE_STACK) logs --no-color --timestamps --tail=$(LOG_TAIL)
	docker ps -a

# pytest exits 5 when the slurm marker selects nothing, so a stack without the fixture fails.
test-integration:
	uv run --no-sync pytest tests/integration -m $(if $(filter slurm,$(STACK)),"integration and slurm",integration) -v

# No `--with-deps` (needs sudo), CI installs the OS libraries itself.
test-e2e:
	cd e2e && { [ -d node_modules ] || npm ci; } && npm run typecheck && npx playwright install chromium && npx playwright test --project=chromium

# Map pixel scenes in the pinned Playwright image, forced to amd64 so arm64 baselines match CI.
# `npm ci` runs on a tmpfs so the host's e2e/node_modules keeps its own binaries.
MAPS_PLATFORM ?= linux/amd64
PLAYWRIGHT_VERSION = $(shell sed -n '/"node_modules\/@playwright\/test"/,/"version"/s/.*"version": "\(.*\)",/\1/p' e2e/package-lock.json)
ifeq ($(shell uname -s),Darwin)
MAPS_NET = -e PYPSA_APP_E2E_URL=$${PYPSA_APP_E2E_URL:-http://host.docker.internal:8000}
else
MAPS_NET = --network host
endif
test-e2e-maps:
	docker run --rm --platform $(MAPS_PLATFORM) --user $$(id -u):$$(id -g) -e HOME=/tmp $(MAPS_NET) \
		-v $(CURDIR):/work --tmpfs /work/e2e/node_modules:exec,uid=$$(id -u),gid=$$(id -g) -w /work/e2e mcr.microsoft.com/playwright:v$(PLAYWRIGHT_VERSION)-noble \
		sh -c "npm ci && npx playwright test --project=maps $(MAPS_ARGS)"

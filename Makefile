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

# Test stack shape: test (default), isolated or slurm, mutually exclusive.
STACK ?= test
$(if $(filter-out test isolated slurm,$(STACK)),$(error STACK must be test, isolated or slurm))
STACK_OVERLAY := $(if $(filter isolated,$(STACK)),-f compose/compose.headless.yaml,$(if $(filter slurm,$(STACK)),-f compose/compose.slurm.yaml,))
STACK_DEP := $(if $(filter slurm,$(STACK)),slurm-fixture,)

COMPOSE := docker compose -f compose/compose.yaml $(MICROVM_OVERLAY) --env-file compose/.env.local

# Test stacks only, never the dev stack.
COMPOSE_STACK := docker compose -f compose/compose.yaml -f compose/compose.test.yaml -f compose/compose.fakellm.yaml $(MICROVM_OVERLAY) $(STACK_OVERLAY) --env-file compose/.env.local

# Follows every service into .compose.log (truncated each time). Disowned so
# closing the terminal does not stop it.
FOLLOW = nohup $(COMPOSE) logs -f > .compose.log 2>&1 & echo "logs -> .compose.log"

# Rebuilds the bind-mounted frontend on every save, into .vite.log. Disowned, so
# after one `make dev` frontend edits are live (hard-refresh); backend uses --reload.
WATCH = cd frontend/app && nohup npx vite build --watch > ../../.vite.log 2>&1 & echo "frontend watch -> .vite.log"

.PHONY: sync lint typecheck test test-slow test-scale test-frontend test-e2e test-stack-up test-stack-down test-stack-logs test-integration dev knowledge check check-compose migration down logs guest-image slurm-fixture chart-gallery bench

.NOTPARALLEL:

# Regenerate the single squashed Alembic revision, bumping its id. Deletes the
# current revision and autogenerates a fresh one from the models, then applies
# it to a throwaway database to prove it upgrades cleanly. Recreate any existing
# database afterwards: the bumped id makes an old one refuse to boot.
migration:
	uv run --no-sync python tools/regenerate_migration.py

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

PYTEST_ARGS ?=

sync:
	uv sync --extra dev --extra server

lint:
	uv run --no-sync pre-commit run --all-files --show-diff-on-failure

typecheck:
	uv run --no-sync mypy

# Later flags win, so `PYTEST_ARGS="-n 0"` runs in-process.
test:
	uv run --no-sync pytest -n auto --dist loadgroup $(PYTEST_ARGS)

test-slow:
	uv run --no-sync pytest -m slow -n auto --dist loadgroup $(PYTEST_ARGS)

test-scale:
	uv run --no-sync pytest -m scale -v --durations=0 $(PYTEST_ARGS)

# design-lint runs from the repo root, the rest in frontend/app.
test-frontend:
	cd frontend/app && { [ -d node_modules ] || npm ci; }
	cd frontend/app && npm run lint
	bash scripts/design-lint.sh
	bash scripts/design-lint-config.sh
	cd frontend/app && npx tsc -b
	cd frontend/app && npm run test:coverage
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

# Docker-only.
check-compose:
	bash scripts/check_compose.sh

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

# For STACK=isolated the caller sets COMPOSE_PROJECT_NAME and APP_PORT.
test-stack-up: knowledge $(GUEST_IMAGE_DEP) $(STACK_DEP)
	scripts/build_fixture_repo.sh
	cd frontend/app && { [ -d node_modules ] || npm ci; }
	cd frontend/app && npx vite build
	PYPSA_APP_VERSION="$$($(SCM_VERSION))" $(COMPOSE_STACK) up -d --build --wait

# --remove-orphans also removes the slurm container whatever STACK this render used.
test-stack-down:
	$(COMPOSE_STACK) down -v --remove-orphans

test-stack-logs:
	$(COMPOSE_STACK) logs --no-color --tail=300
	docker ps -a

# pytest exits 5 when the slurm marker selects nothing, so a stack without the fixture fails.
test-integration:
	uv run --no-sync pytest tests/integration -m $(if $(filter slurm,$(STACK)),"integration and slurm",integration) -v

# No `--with-deps` (needs sudo), CI installs the OS libraries itself.
test-e2e:
	cd e2e && { [ -d node_modules ] || npm ci; } && npm run typecheck && npx playwright install chromium && npx playwright test

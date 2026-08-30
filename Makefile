COMPOSE := docker compose -f compose/compose.yaml --env-file compose/.env.local

# The same stack plus the fixture git server and the test-only env overrides.
COMPOSE_TEST := docker compose -f compose/compose.yaml -f compose/compose.test.yaml --env-file compose/.env.local

# Follows every service into .compose.log (truncated each time). Disowned so
# closing the terminal does not stop it.
FOLLOW = nohup $(COMPOSE) logs -f > .compose.log 2>&1 & echo "logs -> .compose.log"

# Rebuilds the bind-mounted frontend on every save, into .vite.log. Disowned, so
# after one `make dev` frontend edits are live (hard-refresh); backend uses --reload.
WATCH = cd frontend/app && nohup npx vite build --watch > ../../.vite.log 2>&1 & echo "frontend watch -> .vite.log"

.PHONY: dev check down logs test-stack-up test-stack-down test-integration test-e2e

# One command: start the stack (backend --reload) and a frontend watcher. --wait
# blocks until every healthcheck passes, so this returns only once the app is up.
# Edits to either are then live (hard-refresh the browser for frontend). Fast build
# only (no tsc/vitest); `make check` gates commits.
# setuptools_scm reads git on the host (worktree-safe) and the version is passed
# into the image build, so the container never needs .git.
SCM_VERSION = uv run --quiet --with setuptools-scm --no-project python -c 'from setuptools_scm import get_version; print(get_version())'

dev:
	cd frontend/app && [ -d node_modules ] || npm ci
	cd frontend/app && npx vite build
	PYPSA_APP_VERSION="$$($(SCM_VERSION))" $(COMPOSE) up -d --build --wait
	@$(FOLLOW)
	@$(WATCH)

# Every check the repo has, run before committing. Ordered fastest-failure-first
# (the frontend build is by far the slowest), and make stops at the first failure.
# One sync up front, with the extras CI installs, so all three Python steps see
# the same environment. `--no-sync` then keeps them from re-resolving it.
# ruff lints src/ only, because tests/ carries ~200 pre-existing violations that
# are nobody's current job, so widening this glob just makes the target red forever.
# pytest inherits `-m 'not integration'` from pyproject, so the stack-dependent
# suites stay out and `check` never needs Docker.
check:
	uv sync --extra dev --extra server --extra runs --extra agent
	uv run --no-sync ruff check src/
	uv run --no-sync mypy
	uv run --no-sync pytest
	cd frontend/app && npm run lint
	cd frontend/app && npm run build

# Stops the stack and the disowned frontend watcher.
down:
	$(COMPOSE) down
	@pkill -f 'vite build --watch' 2>/dev/null || true

logs:
	@tail -f .compose.log

# Boots the stack the integration and e2e suites run against, which is `dev`
# without the log follower and the frontend watcher, plus the fixture workflow
# repo the gitserver container serves.
# Services are listed explicitly to leave out cliproxy, an external Docker Hub
# image that only bridges a personal Codex subscription in dev and that no test
# needs. Everything else, including the real agent service, boots.
test-stack-up:
	scripts/build_fixture_repo.sh
	cd frontend/app && [ -d node_modules ] || npm ci
	cd frontend/app && npx vite build
	PYPSA_APP_VERSION="$$($(SCM_VERSION))" $(COMPOSE_TEST) up -d --build --wait \
		postgres redis api celery-worker snakedispatch agent gitserver

# -v so the next boot starts from an empty database.
test-stack-down:
	$(COMPOSE_TEST) down -v

# The black-box suite against the stack `test-stack-up` boots. `-m integration`
# on the command line overrides the ini's `-m 'not integration'`, which is what
# keeps these out of a plain `uv run pytest`. Re-runnable against a warm stack.
test-integration:
	uv run --extra dev pytest tests/integration -m integration -v

# The browser journeys, against the same stack `test-stack-up` boots. Start it
# first, this target only drives a browser at it. `npm ci` pins the harness to
# e2e/package-lock.json, and the Chromium build it drives is installed here too.
# The download is cached, so repeat runs only re-check it. No `--with-deps`, since
# that path shells out to `sudo apt-get` on every Linux invocation and would
# prompt for a password inside the recipe. CI installs the OS deps in its own step.
test-e2e:
	cd e2e && npm ci && npx playwright install chromium && npx playwright test

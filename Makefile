COMPOSE := docker compose -f compose/compose.yaml --env-file compose/.env.local

# Follows every service into .compose.log (truncated each time). Disowned so
# closing the terminal does not stop it.
FOLLOW = nohup $(COMPOSE) logs -f > .compose.log 2>&1 & echo "logs -> .compose.log"

# Rebuilds the bind-mounted frontend on every save, into .vite.log. Disowned, so
# after one `make dev` frontend edits are live (hard-refresh); backend uses --reload.
WATCH = cd frontend/app && nohup npx vite build --watch > ../../.vite.log 2>&1 & echo "frontend watch -> .vite.log"

.PHONY: dev check down logs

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

# Full checked build (tsc + vitest + vite), run before committing.
check:
	cd frontend/app && npm run build

# Stops the stack and the disowned frontend watcher.
down:
	$(COMPOSE) down
	@pkill -f 'vite build --watch' 2>/dev/null || true

logs:
	@tail -f .compose.log

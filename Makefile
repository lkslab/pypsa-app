COMPOSE := docker compose -f compose/compose.yaml --env-file compose/.env.local

# Follows every service into .compose.log (truncated each time). Disowned so
# closing the terminal does not stop it.
FOLLOW = nohup $(COMPOSE) logs -f > .compose.log 2>&1 & echo "logs -> .compose.log"

.PHONY: up build down logs

# The frontend is bind-mounted, so `npm run build` goes live without an image
# rebuild. Use `make build` when Python, pyproject.toml or the Dockerfile change.
up:
	$(COMPOSE) up -d
	@$(FOLLOW)

build:
	$(COMPOSE) up -d --build
	@$(FOLLOW)

down:
	$(COMPOSE) down

logs:
	@tail -f .compose.log

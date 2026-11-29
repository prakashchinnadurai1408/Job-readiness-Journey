COMPOSE := docker compose --env-file .env -f infra/compose.yaml

.PHONY: up down migrate seed test config

# Requires Docker Compose v2 with --wait support. Volumes survive down.
up:
	$(COMPOSE) up --build --detach --wait --wait-timeout 300

down:
	$(COMPOSE) down --remove-orphans

migrate:
	$(COMPOSE) run --rm backend python -m alembic upgrade head

seed:
	$(COMPOSE) run --rm backend python -m backend.seed

test:
	pytest

# Quiet validation avoids printing resolved secrets.
config:
	$(COMPOSE) config --quiet

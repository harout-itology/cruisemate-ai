.DEFAULT_GOAL := help
# Run one target at a time, in the order given: `make chunk embed load` relies on it.
.NOTPARALLEL:
.PHONY: help install restart stop chunk embed load test migrate migrate-status migrate-rollback

help: ## Show the available commands
	@awk -F ':.*## ' '/^[a-z-]+:.*## / {printf "  make %-17s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

install: ## Download what is needed and start the site
	@docker info >/dev/null 2>&1 || { echo "Docker is not running. Install or open Docker Desktop, then try again."; exit 1; }
	@[ -f .env ] || cp .env.example .env
	docker compose pull
	docker compose up -d
	@echo "Site started: http://localhost"

# Recreates the container, so nginx, docker-compose.yml and .env changes apply.
restart: ## Restart the site and apply config changes
	docker compose up -d --force-recreate

stop: ## Stop the site
	docker compose down

chunk: ## Download the sources from S3 and split them into chunks
	@command -v uv >/dev/null || { echo "uv is not installed: https://docs.astral.sh/uv/"; exit 1; }
	cd ingest && uv run cruisemate-ingest $(ARGS)

embed: ## Turn new or changed chunks into vectors with Titan (Bedrock)
	cd ingest && uv run cruisemate-embed $(ARGS)

# The database is private: these open the SSH tunnel themselves (see README).
load: ## Put the tables, chunks and vectors in the database (only what changed)
	cd ingest && uv run cruisemate-load $(ARGS)

migrate: ## Create the database and any missing tables
	cd ingest && uv run cruisemate-migrate up

migrate-status: ## Show which migrations ran and which are pending
	cd ingest && uv run cruisemate-migrate status

migrate-rollback: ## Undo the last batch of migrations
	cd ingest && uv run cruisemate-migrate rollback

test: ## Run the ingest tests
	cd ingest && uv run pytest -q

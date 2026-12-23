.DEFAULT_GOAL := help
# Run one target at a time, in the order given: `make chunk embed load` relies on it.
.NOTPARALLEL:
# api/ and ingest/ each have their own uv environment. A shell with one of them
# activated would make uv warn in the other, so recipes never inherit it.
unexport VIRTUAL_ENV
.PHONY: help install restart stop logs geoip tunnel chunk embed load sailings test migrate

help: ## Show the available commands
	@awk -F ':.*## ' '/^[a-z-]+:.*## / {printf "  make %-17s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

install: ## Download what is needed and start the site
	@docker info >/dev/null 2>&1 || { echo "Docker is not running. Install or open Docker Desktop, then try again."; exit 1; }
	@[ -f .env ] || cp .env.example .env
	@[ -f data/geoip/country.mmdb ] || ./api/get-country-file.sh || true
	docker compose pull --ignore-buildable
	docker compose up -d --build
	@echo "Site started: http://localhost"

# Rebuilds the API and recreates the containers, so code, limits.yaml, nginx,
# docker-compose.yml and .env changes apply.
restart: ## Restart the site and apply code and config changes
	docker compose up -d --build --force-recreate

stop: ## Stop the site
	docker compose down

logs: ## Follow the chat API's logs
	docker compose logs -f api

geoip: ## Get this month's IP-to-country file, then run `make restart`
	./api/get-country-file.sh

# Laptop only: the API, `make migrate` and `make load` reach the private
# database through this, so keep it running while you use the project.
tunnel: ## Laptop only: keep the SSH tunnel to the database open (Ctrl+C to close)
	cd ingest && uv run cruisemate-tunnel

chunk: ## Download the sources from S3 and split them into chunks
	@command -v uv >/dev/null || { echo "uv is not installed: https://docs.astral.sh/uv/"; exit 1; }
	cd ingest && uv run cruisemate-ingest $(ARGS)

embed: ## Turn new or changed chunks into vectors with Titan (Bedrock)
	cd ingest && uv run cruisemate-embed $(ARGS)

load: ## Put the tables, chunks and vectors in the database (only what changed)
	cd ingest && uv run cruisemate-load $(ARGS)

# By hand only, never on a schedule. Needs TTK_* in .env and, on a laptop, `make tunnel`.
sailings: ## Get 12 months of sailings and prices from Traveltek (ARGS=--dry-run to save nothing)
	cd ingest && uv run cruisemate-sailings $(ARGS)

migrate: ## Create the database and any missing tables
	cd ingest && uv run cruisemate-migrate up

test: ## Run the ingest, API and page tests
	cd ingest && uv run pytest -q
	cd api && uv run pytest -q
	node --test web/i18n.test.mjs

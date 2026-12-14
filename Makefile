.DEFAULT_GOAL := help
.PHONY: help install restart stop

help: ## Show the available commands
	@awk -F ':.*## ' '/^[a-z]+:.*## / {printf "  make %-9s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

install: ## Download what is needed and start the site
	@docker info >/dev/null 2>&1 || { echo "Docker is not running. Install or open Docker Desktop, then try again."; exit 1; }
	@[ -f .env ] || cp .env.example .env
	docker compose pull
	docker compose up -d
	@echo "Site started: http://localhost:8080"

# Recreates the container, so nginx, docker-compose.yml and .env changes apply.
restart: ## Restart the site and apply config changes
	docker compose up -d --force-recreate
	@echo "Site restarted: http://localhost:8080"

stop: ## Stop the site
	docker compose down

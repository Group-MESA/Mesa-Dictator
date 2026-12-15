.PHONY: help init start start-preview up down restart ps logs clean secrets \
	frontend-build frontend-up frontend-down frontend-logs \
	test test-unit test-component test-security test-integration test-system test-pipeline test-frontend \
	lint format db db-sqlite db-redis db-mongo locust

SHELL := /usr/bin/env bash
DB_TARGET ?= all
DB_LIMIT ?= 10
FRONTEND_IMAGE ?= mesa-frontend
FRONTEND_CONTAINER ?= mesa-frontend

help: ## Show available Makefile targets
	@echo "Monster Tamers (MESA Group) — Available Targets:"
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

init: ## Initialize Python .venv, git hooks, npm deps, Bruno CLI, and TLS secrets
	./scripts/init.sh

start: ## Run pre-flight checks and start backend (Docker) + frontend (HTTPS dev)
	./scripts/start.sh

start-preview: ## Run pre-flight checks and start backend (Docker) + frontend (HTTPS preview)
	./scripts/start.sh --preview

up: ## Start backend Docker Compose stack in background
	docker compose up -d --build --wait

down: ## Stop backend Docker Compose containers (preserving DB volumes)
	docker compose down

restart: ## Restart backend Docker Compose containers
	docker compose restart

ps: ## Show backend Docker Compose container status
	docker compose ps

logs: ## Follow backend Docker Compose logs
	docker compose logs -f

frontend-build: ## Build standalone frontend Docker image (outside backend compose network)
	docker build -t $(FRONTEND_IMAGE) ./src/frontend

frontend-up: frontend-build ## Start standalone frontend Docker container on port 4173 (HTTPS if secrets exist)
	@docker rm -f $(FRONTEND_CONTAINER) >/dev/null 2>&1 || true
	@if [[ -f ./secrets/gateway.crt && -f ./secrets/gateway.key ]]; then \
		echo "[frontend] Starting standalone HTTPS container at https://localhost:4173 ..."; \
		docker run -d --name $(FRONTEND_CONTAINER) -p 4173:4173 \
			-e FRONTEND_TLS_CERT=/app/certs/gateway.crt \
			-e FRONTEND_TLS_KEY=/app/certs/gateway.key \
			-v "$$(pwd)/secrets/gateway.crt:/app/certs/gateway.crt:ro" \
			-v "$$(pwd)/secrets/gateway.key:/app/certs/gateway.key:ro" \
			--security-opt no-new-privileges:true \
			$(FRONTEND_IMAGE); \
	else \
		echo "[frontend] Starting standalone HTTP container at http://localhost:4173 ..."; \
		docker run -d --name $(FRONTEND_CONTAINER) -p 4173:4173 \
			--security-opt no-new-privileges:true \
			$(FRONTEND_IMAGE); \
	fi

frontend-down: ## Stop and remove standalone frontend Docker container
	docker rm -f $(FRONTEND_CONTAINER) >/dev/null 2>&1 || true

frontend-logs: ## Follow standalone frontend Docker container logs
	docker logs -f $(FRONTEND_CONTAINER)

clean: ## Remove generated venv, caches, node_modules, secrets (with confirmation)
	./scripts/clean.sh

secrets: ## Generate local TLS certificates and backend secrets
	./scripts/generate_secrets.sh

test: test-pipeline ## Alias for full test pipeline

test-unit: ## Run all backend Python unit tests
	./scripts/run_tests.sh unit

test-component: ## Run all backend Bruno component tests
	./scripts/run_tests.sh component

test-security: ## Run bandit, pip-audit, and trivy security checks
	./scripts/run_tests.sh security

test-integration: ## Run Gateway integration tests (requires running Docker stack)
	./scripts/run_tests.sh integration

test-system: ## Run end-to-end system tests (requires running Docker stack)
	./scripts/run_tests.sh system

locust: ## Start Locust Web UI container at http://localhost:8089 (requires running Docker stack)
	docker compose -f tests/system/locust/compose.yaml up

test-pipeline: ## Run full CI-like backend test pipeline
	./scripts/run_tests.sh pipeline

test-frontend: ## Run SvelteKit check, Vitest unit tests, and Vite production build
	npm --prefix src/frontend run check
	npm --prefix src/frontend test
	npm --prefix src/frontend run build

lint: ## Run Ruff lint and format checks
	uv run ruff check .
	uv run ruff format --check .

format: ## Auto-format Python code with Ruff
	uv run ruff format .

db: ## Inspect all live db (make db DB_TARGET=duels DB_LIMIT=20)
	./scripts/inspect_dbs.sh $(DB_TARGET) --limit $(DB_LIMIT)

db-sqlite: ## Inspect live SQLite dbs in read-only mode
	./scripts/inspect_dbs.sh sqlite --limit $(DB_LIMIT)

db-redis: ## Inspect live Redis dbs
	./scripts/inspect_dbs.sh redis --limit $(DB_LIMIT)

db-mongo: ## Inspect live logger db (mesa_logs)
	./scripts/inspect_dbs.sh mongo --limit $(DB_LIMIT)

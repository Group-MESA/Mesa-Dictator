.PHONY: help init start start-preview up down restart ps logs clean secrets \
	test test-unit test-component test-security test-integration test-system test-pipeline test-frontend \
	lint format db db-sqlite db-redis db-mongo

SHELL := /usr/bin/env bash
DB_TARGET ?= all
DB_LIMIT ?= 10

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

# Service Startup, Unit Tests & Integration Tests Guide — Monster Tamers (MESA Group)

Quick operational guide to generate secrets, start backend microservices (and the standalone frontend), and run all tests (**Unit**, **Bruno Component**, **Bruno Integration**, **Locust**, and **Security Scans**) from the repository root.

---

## 1. Prerequisites & Virtual Environment Setup (`.venv`)

- **Docker** and **Docker Compose v2** (`docker compose version`)
- **uv** (`uv --version`) — required to run all Python 3.12 commands (`uv run ...`)
- **Node.js 22+** (`node -v`) — for standalone SvelteKit frontend checks/builds and Bruno CLI
- **Bruno** (GUI or CLI `bru`) — for component tests and integration tests

Create the Python 3.12 virtual environment **once** from the repository root using [`requirements-dev.txt`](./requirements-dev.txt) (includes all pinned versions from `requirements-common.txt` + `pytest`, `bandit`, `pip-audit`, `locust`, `ruff`) and enable the Git pre-commit hook:

```bash
uv venv --python 3.12
uv pip install -r requirements-dev.txt
git config core.hooksPath .githooks
```

> From this point on, you can run `uv run ruff check .`, `uv run ruff format .`, `uv run pytest ...`, `uv run bandit ...`, `uv run pip-audit ...` directly (or activate the environment with `source .venv/bin/activate`). Additionally, on every `git commit`, the [`.githooks/pre-commit`](./.githooks/pre-commit) hook automatically runs `ruff check` and `ruff format --check` on staged `.py` files.

---

## 2. Secrets & TLS Certificates Generation (`./secrets/`)

Before starting any backend container, generate the self-signed CA, TLS certificates for the 6 services, the `RS256` JWT key pair, and `secrets/backend.env` (all excluded from Git):

```bash
# Initial generation (idempotent: preserves existing files)
./scripts/generate_secrets.sh

# Or directly with uv
uv run python scripts/generate_secrets.py

# Force regeneration of all certificates and secrets
./scripts/generate_secrets.sh --force
```

> **Note**: if you are working on a feature branch before `feature-infrastructure-secrets` is merged into `dev`, make sure `compose.yaml` and `scripts/generate_secrets.*` are present in your current branch.

---

## 3. Starting the Services

### 3.1 Full Backend Startup (Docker Compose)

Start all **6 HTTPS microservices** (`gateway:8443`, `registration:8001`, `login:8002`, `cards_team:8003`, `duels:8004`, `logger:8005`) and the **4 dedicated datastores** (`registration-redis`, `login-redis`, `duels-redis` with AOF, `logger-mongo`):

```bash
# Build and start in foreground
docker compose up --build

# Or in background (detached)
docker compose up --build -d

# Check container status and healthchecks
docker compose ps

# View logs for a specific service (e.g., cards_team)
docker compose logs -f cards_team
```

Quick check for the HTTPS Gateway (`https://localhost:8443/health`):
```bash
curl --cacert ./secrets/ca.crt https://localhost:8443/health
```

### 3.2 Isolated Startup of `cards_team` (`:8003`)

#### A) Via Docker (single-service build)
```bash
docker build -t mesa-cards-team:local ./src/backend/cards_team

docker run --rm --name cards_team_local \
  -p 8003:8003 \
  --env-file ./secrets/backend.env \
  -e PORT=8003 \
  -e SQLITE_PATH=/app/db/cards_team.db \
  -e CATALOG_PATH=/app/cards/catalog.json \
  -e CARDS_IMG_DIR=/app/cards/img \
  -e AVATARS_DIR=/app/avatars \
  -e CA_CERT_PATH=/app/secrets/ca.crt \
  -e JWT_PUBLIC_KEY_PATH=/app/secrets/jwt_public.pem \
  -e TLS_CERT_PATH=/app/secrets/cards_team.crt \
  -e TLS_KEY_PATH=/app/secrets/cards_team.key \
  -v "$(pwd)/cards:/app/cards:ro" \
  -v "$(pwd)/secrets/ca.crt:/app/secrets/ca.crt:ro" \
  -v "$(pwd)/secrets/cards_team.crt:/app/secrets/cards_team.crt:ro" \
  -v "$(pwd)/secrets/cards_team.key:/app/secrets/cards_team.key:ro" \
  -v "$(pwd)/secrets/jwt_public.pem:/app/secrets/jwt_public.pem:ro" \
  mesa-cards-team:local
```

#### B) Locally with `uv` (without Docker, useful for debugging/isolated Bruno)
```bash
set -a && source ./secrets/backend.env && set +a

SQLITE_PATH="/tmp/cards_team_local.db" \
CATALOG_PATH="./cards/catalog.json" \
CARDS_IMG_DIR="./cards/img" \
AVATARS_DIR="/tmp/cards_team_local_avatars" \
JWT_PUBLIC_KEY_PATH="./secrets/jwt_public.pem" \
uv run --isolated --python 3.12 --with-requirements src/backend/cards_team/requirements.txt \
  uvicorn src.backend.cards_team.app.main:app \
  --host 127.0.0.1 --port 8003 \
  --ssl-certfile ./secrets/cards_team.crt \
  --ssl-keyfile ./secrets/cards_team.key
```

Verify local `cards_team` healthcheck:
```bash
curl --cacert ./secrets/ca.crt https://localhost:8003/health
```

### 3.3 Starting the Standalone Frontend (SvelteKit 5)

The frontend runs **outside** the backend Docker Compose network and calls only `https://localhost:8443`:

```bash
# Standalone Docker container
docker build -t mesa-frontend ./src/frontend
docker run --rm -p 4173:4173 mesa-frontend

# Or in local development mode
cd src/frontend
npm ci
npm run check
npm run dev
```

---

## 4. Running Unit & System Tests (`pytest` / `scripts/run_tests.sh`)

All unit tests live inside their respective service directory (`src/backend/<service>/tests/unit/`), while system tests reside in `tests/system/`. Use [`scripts/run_tests.sh`](./scripts/run_tests.sh) or `pytest` directly (configured in [`pytest.ini`](./pytest.ini)):

```bash
# All unit tests across all microservices + system tests
./scripts/run_tests.sh unit all
# or: uv run python -m pytest -v

# Single service (gateway, registration, login, cards_team, duels, logger)
./scripts/run_tests.sh unit cards_team -v
./scripts/run_tests.sh unit logger -v
./scripts/run_tests.sh unit duels -v

# Infrastructure system tests only (tests/system)
./scripts/run_tests.sh system -v

# Unit + component tests for a single service
./scripts/run_tests.sh service cards_team

# Full local pipeline (Stage 1: Ruff + Unit/System -> Stage 2: Bandit + pip-audit)
./scripts/run_tests.sh pipeline
```

---

## 5. Running Bruno Component Tests (per Service)

Component collections are in `src/backend/<service>/tests/component/` (`cards_team`, `duels`, `registration`, `login`, `logger`), with at least one `2xx` and one `4xx` test per endpoint:

```bash
# Single service via unified runner
./scripts/run_tests.sh component cards_team
./scripts/run_tests.sh component duels
./scripts/run_tests.sh component registration
./scripts/run_tests.sh component login
./scripts/run_tests.sh component logger

# All 5 internal services sequentially
./scripts/run_tests.sh component all

# Or directly via the service script (e.g., cards_team with custom options)
./src/backend/cards_team/tests/component/run_component_tests.sh --port 18003 --output /tmp/cards_team_bruno_report.json
./src/backend/cards_team/tests/component/run_component_tests.sh --keep-alive
```

---

## 6. Running End-to-End Integration & Live System Tests (via API Gateway)

Integration and live system tests verify the entire architecture **exclusively through the Gateway** (`https://localhost:8443`) plus hardening/recovery on the Docker Compose stack.

1. Generate secrets (Section 2) and start the clean full backend stack:
   ```bash
   docker compose up --build -d --wait
   docker compose ps
   ```
2. Run the integration tests (30 Bruno requests + `pytest` suite in `tests/integration/`) and live system tests (`tests/system/test_system_e2e.py`: non-root/TLS hardening, `US-25` crash recovery, `logger` pull to MongoDB, and Locust smoke test):
   ```bash
   # Integration (Bruno + pytest)
   ./scripts/run_tests.sh integration

   # Live System E2E (Docker Compose hardening, US-25 recovery, logger, Locust smoke)
   ./scripts/run_tests.sh system-live -v

   # Or full 3-stage local pipeline (Ruff/Unit -> Security -> Integration + Live System)
   ./scripts/run_tests.sh pipeline --with-live
   ```

---

## 7. System Performance Test (Locust) & Security Analysis

### Locust (against Gateway `https://localhost:8443` only)
```bash
# Web UI at http://localhost:8089
uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443

# Headless mode (e.g., 20 users, spawn rate 5/s for 60s)
uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443 \
  --headless -u 20 -r 5 -t 60s
```

### Lint, Formatting & Security Scans (`ruff`, `bandit`, `pip-audit`, `trivy`)
```bash
# Python lint & formatting (configured in ruff.toml)
./scripts/run_tests.sh lint

# Security scans on a single service or the entire backend (Bandit on app/ only, + pip-audit)
./scripts/run_tests.sh security gateway
./scripts/run_tests.sh security all

# Trivy (filesystem vuln/secret + build & scan backend Docker images, via local trivy or aquasec/trivy container)
./scripts/run_tests.sh trivy fs
./scripts/run_tests.sh trivy duels
./scripts/run_tests.sh trivy all

# Manual Python static analysis (zero High/Medium issues)
uv run python -m bandit -r src/backend/*/app -ll -ii

# Vulnerability audit on pinned dependencies (common + per-service)
uv run python -m pip_audit -r requirements-common.txt
for req in src/backend/*/requirements.txt; do
  echo "=== Auditing $req ==="
  uv run python -m pip_audit -r "$req"
done
```

---

## 8. Stopping, Volume Reset & Troubleshooting

```bash
# Stop containers while preserving persistent volumes
docker compose down

# Full reset (also removes SQLite DBs, Redis AOF, avatars, and MongoDB volumes)
docker compose down -v
```

### Common Issues
- **`failed to connect to the docker API` / missing `docker.sock`**: start the Docker daemon (`sudo systemctl start docker` on Linux or launch Docker Desktop).
- **Self-signed TLS error in `curl`/Bruno**: pass `--cacert ./secrets/ca.crt` to `curl` (or import `./secrets/ca.crt` in Bruno).
- **`TypeError: get_logger() takes 1 positional argument...` in FastAPI**: read [`WARNING.md`](./WARNING.md) — every `FastAPI(...)` instance must include `telemetry={"tracing": False, "metrics": False, "logs": False}`.

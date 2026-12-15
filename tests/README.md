# Testing Suite — Monster Tamers (MESA Group)

Official test structure for all 4 team members.

## 1. Directory Structure

### Service Tests (inside each microservice `src/backend/<service>/tests/`)
- **`src/backend/<service>/tests/unit/`**: `pytest` unit tests for business logic (`service.py`, FSM, Bloom Filter, crypto, validators) across all 6 services (`gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`).
- **`src/backend/<service>/tests/component/`**: isolated Bruno collections + automated runners for each of the **5 internal microservices** (`registration`, `login`, `cards_team`, `duels`, `logger`).
  - Course requirement: **every endpoint** must have at least 1 valid test (`2xx`) and at least 1 invalid test (`4xx`), with assertions on both status code and payload (not just `status == 200`).

### Integration and System Tests (root `./tests/`)
- **`tests/integration/`**:
  - `tests/integration/bruno/`: end-to-end Bruno collection (30 requests `01`..`30`) + runner `tests/integration/run_integration_tests.sh`.
  - `tests/integration/test_gateway_integration.py`: `pytest` suite (`@pytest.mark.live`) against `https://localhost:8443` (with TLS verification via `./secrets/ca.crt`, covering victory/reward/stage unlock, team swap, user isolation, and JWT revocation).
- **`tests/system/`**:
  - `tests/system/test_generate_secrets.py`: offline tests for secrets infrastructure and TLS certificates (`./scripts/run_tests.sh system`).
  - `tests/system/test_system_e2e.py`: live Docker Compose suite (`@pytest.mark.live`, `./scripts/run_tests.sh system-live`) covering container health/non-root/TLS, real `US-25` crash recovery (`duels` container restart + Redis `FLUSHALL` with restoration from encrypted SQLite), `logger` pull verification on MongoDB without secret leaks, and headless Locust smoke test.
  - `tests/system/locust/locustfile.py` & `tests/system/locust/compose.yaml`: realistic `FastHttpUser` Locust performance suite (with Docker Web UI at `http://localhost:8089` via `make locust`) targeting **exclusively** the Gateway (`https://localhost:8443` / `https://gateway:8443`). For high-concurrency benchmarks from a single host IP, tune `AUTH_RATE_LIMIT_REQUESTS` (default `200`) and `PBKDF2_ITERATIONS` (default `100000`) via environment variables in `compose.yaml`.

## 2. Export for Submission (`docs/`)
Before the final merge to `main`, export the Bruno collections in JSON format into `docs/bruno/` (using Bruno CLI `bru export` or Export Collection -> Bruno JSON from the GUI) and keep the copy of `tests/system/locust/locustfile.py` synchronized in `docs/locust/locustfile.py`.

## 3. Quick Commands (`scripts/run_tests.sh`)
```bash
# Single service — unit tests
./scripts/run_tests.sh unit duels
uv run python -m pytest src/backend/duels/tests/unit

# Single service — Bruno component tests
./scripts/run_tests.sh component cards_team

# Single service — unit + component tests together
./scripts/run_tests.sh service registration

# All unit tests across all services + system tests
./scripts/run_tests.sh unit all
uv run python -m pytest

# End-to-end integration tests (Bruno + pytest against Gateway https://localhost:8443)
./scripts/run_tests.sh integration
./scripts/run_tests.sh integration --bruno-only
./scripts/run_tests.sh integration --pytest-only

# System tests (offline secrets + live E2E on Docker Compose + Locust)
./scripts/run_tests.sh system
./scripts/run_tests.sh system-live -v
uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443

# Security scans (Bandit + pip-audit + Trivy)
./scripts/run_tests.sh security gateway
./scripts/run_tests.sh security all
./scripts/run_tests.sh trivy fs
./scripts/run_tests.sh trivy all

# Full local pipeline (Stage 1: Ruff + Unit/Offline System -> Stage 2: Bandit + pip-audit + Trivy -> Stage 3 live)
./scripts/run_tests.sh pipeline
./scripts/run_tests.sh pipeline --with-trivy --with-live
```

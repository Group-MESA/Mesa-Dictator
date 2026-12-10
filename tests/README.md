# Testing Suite — Monster Tamers (Gruppo MESA)

Struttura ufficiale dei test per tutti e 4 i membri del team.

## 1. Struttura Cartelle

### Test di Servizio (dentro ciascun microservizio `src/backend/<service>/tests/`)
- **`src/backend/<service>/tests/unit/`**: unit test `pytest` della business logic (`service.py`, FSM, Bloom Filter, crypto, validatori) per tutti e 6 i servizi (`gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`).
- **`src/backend/<service>/tests/component/`**: collection Bruno isolate + runner automatici per ciascuno dei **5 microservizi interni** (`registration`, `login`, `cards_team`, `duels`, `logger`).
  - Requisito del corso: **ogni endpoint** deve avere almeno 1 test valido (`2xx`) e almeno 1 test invalido (`4xx`), con asserzioni su status code e payload (non solo `status == 200`).

### Test di Integrazione e di Sistema (root `./tests/`)
- **`tests/integration/`**:
  - `tests/integration/bruno/`: collection Bruno end-to-end (30 richieste `01`..`30`) + runner `tests/integration/run_integration_tests.sh`.
  - `tests/integration/test_gateway_integration.py`: suite `pytest` (`@pytest.mark.live`) contro `https://localhost:8443` (con verifica TLS via `./secrets/ca.crt`, copertura vittoria/reward/sblocco stage, team swap, isolamento utenti e revoca JWT).
- **`tests/system/`**:
  - `tests/system/test_generate_secrets.py`: test offline infrastruttura segreti e certificati TLS (`./scripts/run_tests.sh system`).
  - `tests/system/test_system_e2e.py`: suite live Docker Compose (`@pytest.mark.live`, `./scripts/run_tests.sh system-live`) su health/non-root/TLS container, crash recovery reale `US-25` (restart container `duels` + `FLUSHALL` Redis con ripristino da SQLite cifrato), verifica pull `logger` su MongoDB senza leak di segreti e smoke test Locust headless.
  - `tests/system/locust/locustfile.py`: suite di performance Locust rivolta **esclusivamente** al Gateway (`https://localhost:8443`).

## 2. Export per la Consegna (`docs/`)
Prima del merge finale su `main`, esportare le collection Bruno in formato JSON dentro `docs/bruno/` (usando Bruno CLI `bru export` o Export Collection -> Bruno JSON dalla GUI) e mantenere sincronizzata la copia di `tests/system/locust/locustfile.py` in `docs/locust/locustfile.py`.

## 3. Comandi Rapidi (`scripts/run_tests.sh`)
```bash
# Singolo servizio — unit test
./scripts/run_tests.sh unit duels
uv run python -m pytest src/backend/duels/tests/unit

# Singolo servizio — Bruno component test
./scripts/run_tests.sh component cards_team

# Singolo servizio — unit + component test insieme
./scripts/run_tests.sh service registration

# Tutti gli unit test di tutti i servizi + system test
./scripts/run_tests.sh unit all
uv run python -m pytest

# Integration test end-to-end (Bruno + pytest contro Gateway https://localhost:8443)
./scripts/run_tests.sh integration
./scripts/run_tests.sh integration --bruno-only
./scripts/run_tests.sh integration --pytest-only

# System test (offline segreti + live E2E su Docker Compose + Locust)
./scripts/run_tests.sh system
./scripts/run_tests.sh system-live -v
uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443

# Security scans (Bandit + pip-audit + Trivy)
./scripts/run_tests.sh security gateway
./scripts/run_tests.sh security all
./scripts/run_tests.sh trivy fs
./scripts/run_tests.sh trivy all

# Pipeline completa locale (Stage 1: Ruff + Unit/Offline System -> Stage 2: Bandit + pip-audit + Trivy -> Stage 3 live)
./scripts/run_tests.sh pipeline
./scripts/run_tests.sh pipeline --with-trivy --with-live
```

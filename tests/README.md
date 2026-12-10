# Testing Suite — Monster Tamers (Gruppo MESA)

Struttura ufficiale dei test per tutti e 4 i membri del team.

## 1. Struttura Cartelle

### Test di Servizio (dentro ciascun microservizio `src/backend/<service>/tests/`)
- **`src/backend/<service>/tests/unit/`**: unit test `pytest` della business logic (`service.py`, FSM, Bloom Filter, crypto, validatori) per tutti e 6 i servizi (`gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`).
- **`src/backend/<service>/tests/component/`**: collection Bruno isolate + runner automatici per ciascuno dei **5 microservizi interni** (`registration`, `login`, `cards_team`, `duels`, `logger`).
  - Requisito del corso: **ogni endpoint** deve avere almeno 1 test valido (`2xx`) e almeno 1 test invalido (`4xx`), con asserzioni su status code e payload (non solo `status == 200`).

### Test di Integrazione e di Sistema (root `./tests/`)
- **`tests/integration/`**: collection Bruno end-to-end (`tests/integration/bruno/`) + script runner (`tests/integration/run_integration_tests.sh`) contro l'API Gateway (`https://localhost:8443`) con l'intera architettura avviata via `docker compose up`.
- **`tests/system/`**: test di sistema e infrastruttura trasversali (`tests/system/test_generate_secrets.py`) + suite di performance Locust (`tests/system/locust/locustfile.py`) rivolta **esclusivamente** al Gateway (`https://localhost:8443`).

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

# Integration test end-to-end (via Gateway https://localhost:8443)
./scripts/run_tests.sh integration

# System test (infrastruttura segreti + Locust)
./scripts/run_tests.sh system
uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443

# Security scans (singolo servizio o tutti)
./scripts/run_tests.sh security gateway
./scripts/run_tests.sh security all

# Pipeline completa locale (Stage 1: Ruff + Unit/System -> Stage 2: Bandit + pip-audit)
./scripts/run_tests.sh pipeline
./scripts/run_tests.sh pipeline --with-components
```

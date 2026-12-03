# Testing Suite — Monster Tamers (Gruppo MESA)

Struttura ufficiale dei test per tutti e 4 i membri del team.

## 1. Struttura Cartelle
- `tests/unit/<service>/`: unit test `pytest` della business logic (`service.py`, FSM, Bloom Filter, crypto, validatori).
- `tests/bruno/components/<service>/`: collection Bruno isolate per ciascuno dei **5 microservizi interni** (`registration`, `login`, `cards_team`, `duels`, `logger`).
  - Requisito del corso: **ogni endpoint** deve avere almeno 1 test valido (`2xx`) e almeno 1 test invalido (`4xx`), con asserzioni su status code e payload (non solo `status == 200`).
- `tests/bruno/integration/`: collection Bruno end-to-end contro l'API Gateway (`https://localhost:8443`) con tutta l'architettura avviata via `docker compose up`.
- `tests/locust/locustfile.py`: test di performance Locust rivolti **esclusivamente** al Gateway (`https://localhost:8443`).

## 2. Export per la Consegna (`docs/`)
Prima del merge finale su `main`, esportare le collection Bruno in formato JSON dentro `docs/bruno/` (usando Bruno CLI `bru export` o Export Collection -> Bruno JSON dalla GUI) e mantenere sincronizzata la copia di `tests/locust/locustfile.py` in `docs/locust/locustfile.py`.

## 3. Comandi Rapidi
```bash
# Unit test Python
uv run pytest tests/unit

# Analisi statica e dipendenze (esempio per un servizio)
uv run bandit -r src/backend/<service>/app -ll
uv run pip-audit -r src/backend/<service>/requirements.txt

# Locust (headless o UI web su http://localhost:8089)
uv run locust -f tests/locust/locustfile.py --host https://localhost:8443
```

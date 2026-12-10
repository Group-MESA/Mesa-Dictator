# Guida Avvio Servizi, Unit Test & Integration Test — Monster Tamers (Gruppo MESA)

Guida operativa rapida per generare i segreti, avviare i microservizi backend (e il frontend standalone) ed eseguire tutti i test (**Unit**, **Bruno Component**, **Bruno Integration**, **Locust** e **Security Scans**) dalla root del repository.

---

## 1. Prerequisiti & Setup Virtual Environment (`.venv`)

- **Docker** e **Docker Compose v2** (`docker compose version`)
- **uv** (`uv --version`) — richiesto per eseguire tutti i comandi Python 3.12 (`uv run ...`)
- **Node.js 22+** (`node -v`) — per check/build del frontend standalone SvelteKit e Bruno CLI
- **Bruno** (GUI oppure CLI `bru`) — per component test e integration test

Crea il virtual environment Python 3.12 **una sola volta** dalla root del repository usando [`requirements-dev.txt`](./requirements-dev.txt) (include tutte le versioni bloccate di `requirements-common.txt` + `pytest`, `bandit`, `pip-audit`, `locust`, `ruff`) e attiva il Git pre-commit hook:

```bash
uv venv --python 3.12
uv pip install -r requirements-dev.txt
git config core.hooksPath .githooks
```

> Da questo momento puoi eseguire direttamente `uv run ruff check .`, `uv run ruff format .`, `uv run pytest ...`, `uv run bandit ...`, `uv run pip-audit ...` (oppure attivare l'ambiente con `source .venv/bin/activate`). Inoltre, ad ogni `git commit` l'hook [`.githooks/pre-commit`](./.githooks/pre-commit) eseguirà automaticamente `ruff check` e `ruff format --check` sui file `.py` staged.

---

## 2. Generazione Segreti & Certificati TLS (`./secrets/`)

Prima di avviare qualsiasi container backend, genera la CA self-signed, i certificati TLS dei 6 servizi, la coppia chiavi JWT `RS256` e il file `secrets/backend.env` (tutti esclusi da Git):

```bash
# Generazione iniziale (idempotente: preserva i file già presenti)
./scripts/generate_secrets.sh

# Oppure direttamente con uv
uv run python scripts/generate_secrets.py

# Rigenerazione forzata di tutti i certificati e segreti
./scripts/generate_secrets.sh --force
```

> **Nota**: se stai lavorando su un feature branch prima del merge di `feature-infrastructure-secrets` su `dev`, assicurati che `compose.yaml` e `scripts/generate_secrets.*` siano presenti nel branch corrente.

---

## 3. Avvio dei Servizi

### 3.1 Avvio Completo del Backend (Docker Compose)

Avvia tutti i **6 microservizi HTTPS** (`gateway:8443`, `registration:8001`, `login:8002`, `cards_team:8003`, `duels:8004`, `logger:8005`) e i **4 datastore dedicati** (`registration-redis`, `login-redis`, `duels-redis` con AOF, `logger-mongo`):

```bash
# Build e avvio in foreground
docker compose up --build

# Oppure in background (detached)
docker compose up --build -d

# Verifica stato e healthcheck dei container
docker compose ps

# Visualizza i log di un servizio specifico (es. cards_team)
docker compose logs -f cards_team
```

Verifica rapida del Gateway HTTPS (`https://localhost:8443/health`):
```bash
curl --cacert ./secrets/ca.crt https://localhost:8443/health
```

### 3.2 Avvio Isolato del Servizio `cards_team` (`:8003`)

#### A) Tramite Docker (build del singolo servizio)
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

#### B) In locale con `uv` (senza Docker, utile per debug/Bruno isolato)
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

Verifica healthcheck locale `cards_team`:
```bash
curl --cacert ./secrets/ca.crt https://localhost:8003/health
```

### 3.3 Avvio del Frontend Standalone (SvelteKit 5)

Il frontend gira **fuori** dalla rete Docker Compose backend e chiama solo `https://localhost:8443`:

```bash
# Container Docker standalone
docker build -t mesa-frontend ./src/frontend
docker run --rm -p 4173:4173 mesa-frontend

# Oppure in modalità sviluppo locale
cd src/frontend
npm ci
npm run check
npm run dev
```

---

## 4. Esecuzione Unit & System Tests (`pytest` / `scripts/run_tests.sh`)

Tutti gli unit test vivono dentro la cartella del rispettivo servizio (`src/backend/<service>/tests/unit/`), mentre i test di sistema risiedono in `tests/system/`. Usa [`scripts/run_tests.sh`](./scripts/run_tests.sh) oppure `pytest` direttamente (configurato in [`pytest.ini`](./pytest.ini)):

```bash
# Tutti gli unit test di tutti i microservizi + system test
./scripts/run_tests.sh unit all
# oppure: uv run python -m pytest -v

# Singolo servizio (gateway, registration, login, cards_team, duels, logger)
./scripts/run_tests.sh unit cards_team -v
./scripts/run_tests.sh unit logger -v
./scripts/run_tests.sh unit duels -v

# Solo system test infrastrutturali (tests/system)
./scripts/run_tests.sh system -v

# Unit + component test di un singolo servizio
./scripts/run_tests.sh service cards_team

# Intera pipeline locale (Stage 1: Ruff + Unit/System -> Stage 2: Bandit + pip-audit)
./scripts/run_tests.sh pipeline
```

---

## 5. Esecuzione Bruno Component Tests (per Servizio)

Le collection component sono in `src/backend/<service>/tests/component/` (`cards_team`, `duels`, `registration`, `login`, `logger`), con almeno un test `2xx` e uno `4xx` per ogni endpoint:

```bash
# Singolo servizio tramite runner unificato
./scripts/run_tests.sh component cards_team
./scripts/run_tests.sh component duels
./scripts/run_tests.sh component registration
./scripts/run_tests.sh component login
./scripts/run_tests.sh component logger

# Tutti i 5 servizi interni in sequenza
./scripts/run_tests.sh component all

# Oppure direttamente lo script del servizio (es. cards_team con opzioni personalizzate)
./src/backend/cards_team/tests/component/run_component_tests.sh --port 18003 --output /tmp/cards_team_bruno_report.json
./src/backend/cards_team/tests/component/run_component_tests.sh --keep-alive
```

---

## 6. Esecuzione Integration & Live System Tests End-to-End (via API Gateway)

Gli integration e system test live verificano l'intera architettura **esclusivamente attraverso il Gateway** (`https://localhost:8443`) + hardening/recovery sullo stack Docker Compose.

1. Genera i segreti (Sezione 2) e avvia l'intero stack backend pulito:
   ```bash
   docker compose up --build -d --wait
   docker compose ps
   ```
2. Esegui gli integration test (30 richieste Bruno + suite `pytest` in `tests/integration/`) e i live system test (`tests/system/test_system_e2e.py`: hardening non-root/TLS, crash recovery `US-25`, pull `logger` su MongoDB e smoke Locust):
   ```bash
   # Integration (Bruno + pytest)
   ./scripts/run_tests.sh integration

   # Live System E2E (Docker Compose hardening, US-25 recovery, logger, Locust smoke)
   ./scripts/run_tests.sh system-live -v

   # Oppure intera pipeline locale a 3 stage (Ruff/Unit -> Security -> Integration + System Live)
   ./scripts/run_tests.sh pipeline --with-live
   ```

---

## 7. System Performance Test (Locust) & Analisi di Sicurezza

### Locust (solo contro il Gateway `https://localhost:8443`)
```bash
# Interfaccia web su http://localhost:8089
uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443

# Modalità headless (es. 20 utenti, spawn rate 5/s per 60s)
uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443 \
  --headless -u 20 -r 5 -t 60s
```

### Lint, Formattazione & Security Scans (`ruff`, `bandit`, `pip-audit`, `trivy`)
```bash
# Lint & formattazione Python (configurazione in ruff.toml)
./scripts/run_tests.sh lint

# Security scans su singolo servizio o su tutto il backend (Bandit solo su app/, + pip-audit)
./scripts/run_tests.sh security gateway
./scripts/run_tests.sh security all

# Trivy (filesystem vuln/secret + build & scan immagini Docker backend, via trivy locale o container aquasec/trivy)
./scripts/run_tests.sh trivy fs
./scripts/run_tests.sh trivy duels
./scripts/run_tests.sh trivy all

# Analisi statica Python manuale (zero issue High/Medium)
uv run python -m bandit -r src/backend/*/app -ll -ii

# Audit vulnerabilità dipendenze pin-nate (comuni + per servizio)
uv run python -m pip_audit -r requirements-common.txt
for req in src/backend/*/requirements.txt; do
  echo "=== Auditing $req ==="
  uv run python -m pip_audit -r "$req"
done
```

---

## 8. Arresto, Reset Volumi & Troubleshooting

```bash
# Arresta i container mantenendo i volumi persistenti
docker compose down

# Reset completo (elimina anche volumi DB SQLite, Redis AOF, avatar e MongoDB)
docker compose down -v
```

### Problemi Comuni
- **`failed to connect to the docker API` / `docker.sock` assente**: avvia il daemon Docker (`sudo systemctl start docker` su Linux o avvia Docker Desktop).
- **Errore TLS self-signed in `curl`/Bruno**: passa `--cacert ./secrets/ca.crt` a `curl` (o importa `./secrets/ca.crt` in Bruno).
- **`TypeError: get_logger() takes 1 positional argument...` su FastAPI**: leggi [`WARNING.md`](./WARNING.md) — ogni istanza `FastAPI(...)` deve includere `telemetry={"tracing": False, "metrics": False, "logs": False}`.

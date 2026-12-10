# GEMINI.md — Istruzioni Operative per Assistenti AI (Monster Tamers — Gruppo MESA)

Sei un assistente AI al servizio del **Gruppo MESA** (Enrico, Simone, Mario, Antonio) per il progetto universitario **ASE 2026/2027 — Monster Tamers**.

---

## 1. Lettura Obbligatoria Prima di Ogni Attività

Prima di progettare, modificare o generare codice in questo repository, **leggi e allineati** sempre con i seguenti file canonici del progetto (tutti i percorsi sono relativi alla root del repository):
1. [GUIDELINE.md](./GUIDELINE.md) — Convenzioni sviluppatori, ownership, stack comune bloccato, crittografia DB, sicurezza e testing.
2. [docs/api-contracts.md](./docs/api-contracts.md) — Architettura completa, meccaniche di gioco, campagna lineare + Boss Gabibbo e contratti REST dettagliati.
3. [docs/openapi/](./docs/openapi/) — Specifiche OpenAPI 3.1 di `gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`.
4. [cards/catalog.json](./cards/catalog.json) — Catalogo ufficiale delle 20 carte collezionabili + carta Boss Finale (`gabibbo`) con stats, fazioni, passive e immagini in `./cards/img/`.
5. [docs_blob/game_core_state_machine/game_fsm.txt](./docs_blob/game_core_state_machine/game_fsm.txt) — Macchina a stati ufficiale dei duelli (`Setup` $\rightarrow$ `PlayerTurn` $\rightarrow$ ... $\rightarrow$ `ESCAPE`/`AssignReward`/`UnlockNextStage` $\rightarrow$ `GameOver`).
6. [src/frontend/package.json](./src/frontend/package.json) — Configurazione SvelteKit 5 + TypeScript del frontend standalone.
7. [WARNING.md](./WARNING.md) — **AVVISO CRITICO OBBLIGATORIO**: incompatibilità runtime tra `fastapi==0.165.1` e `opentelemetry-api==1.46.0` e parametro obbligatorio `telemetry={"tracing": False, "metrics": False, "logs": False}` su ogni istanza `FastAPI(...)`.

---

## 2. Vincoli Non Negoziabili (Invarianti di Progetto)

### Architettura & Confini
- **1 Gateway + 5 Microservizi Interni + 1 Frontend Standalone**:
  - `gateway` (Antonio, `:8443`), `registration` (Simone, `:8001`), `login` (Simone, `:8002`), `cards_team` (Enrico, `:8003`), `duels` (Enrico, `:8004`), `logger` (Mario, `:8005`), `frontend` (SvelteKit container separato fuori dalla rete Compose backend).
- **Infrastruttura, Segreti & Docker Compose**: **Mario** (`scripts/generate_secrets.*`, `secrets/`, `compose.yaml`).
- **NO Shared Database**: nessun servizio accede al DB SQLite, Redis o MongoDB di un altro servizio.
- **DAG Aciclico**: `gateway -> {registration, login, cards_team, duels}`, `login -> registration` (Bloom Filter + verifica credenziali), `duels -> cards_team`, `logger -> {gateway, registration, login, cards_team, duels}` (**pull periodico** su `GET /internal/logs`, mai push verso `logger` e mai `gateway -> logger`).

### Stack Tecnologico Bloccato (NON Modificare Versioni)
- Usa **esclusivamente** le versioni pin-nate (`==`) elencate nella Sezione 2 di [GUIDELINE.md](./GUIDELINE.md) (`Python 3.12`, `fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `email-validator==2.4.0`, `httpx==0.29.0`, `PyJWT[crypto]==2.15.1`, `argon2-cffi==25.1.0`, `cryptography==51.0.0`, `aiosqlite==0.22.1`, `redis==8.2.0`, `pymongo==4.20.2`, `motor==3.7.1`, `python-multipart==0.0.34`, `pytest==9.2.0`, `bandit==1.9.4`, `pip-audit==2.10.1`, `locust==2.48.0`, `ruff==0.17.6`).
- Esegui sempre i comandi Python locali con `uv run python` (o `uv run pytest`, `uv run bandit`, `uv run ruff`, ecc.).
- **Fix obbligatoria `FastAPI(...)`** (vedi [WARNING.md](./WARNING.md)): in tutti i microservizi, istanziare sempre `FastAPI(..., telemetry={"tracing": False, "metrics": False, "logs": False})` per evitare il crash `TypeError` di `fastapi==0.165.1` con `opentelemetry-api==1.46.0` senza alterare i pin.

### Regole di Implementazione & Sicurezza
- **OBBLIGATORIO `match ... case` su dizionari e JSON**: usa sempre il costrutto `match` di Python 3.12 quando elabori dizionari o payload JSON (azioni duello, parsing messaggi inter-servizio, eventi log, mapping errori) evitando `if/elif` annidati.
- **Database Cifrati per Utente**:
  - `registration.db`: password Argon2id + pepper; `user_dek` AES-256-GCM wrappata con chiave derivata dalla password dell'utente (`PBKDF2-HMAC-SHA256` + `kdf_salt`) per cifrare i dati sensibili a riposo.
  - `cards_team.db`, `duels.db` e stati Redis sensibili: cifratura a riposo AES-256-GCM per utente con chiave derivata per-utente (`HKDF-SHA256`).
- **HTTPS & Non-Root**: tutti i container girano come `USER appuser` (non-root) ed espongono solo HTTPS TLS self-signed. Nessun segreto o chiave privata va committato su Git.
- **Zero Trust sull'Identity**: `user_id` letto solo da `claims["sub"]` del JWT `RS256` verificato; endpoint `/internal/*` protetti con `X-Internal-Service-Token`.

### Regole di Gioco Canoniche
- **Faction Bonus**: il bonus della fazione scelta (`DX`: +5% ATK, `SX`: +5% DEF) si applica **solo** quando tutte le carte vive schierate sul tavolo hanno lo stesso orientamento (`DX` o `SX`).
- **Fuga (`ESCAPE`)**: nessun tasto `ABANDON`; `ESCAPE` è sempre consentita e **assicurata al 100%** (nessun tiro probabilistico), termina il duello con `outcome = "escaped"` senza reward.
- **Encounter Lineari + Boss Gabibbo**: sequenza progressiva `stage_1 -> ... -> stage_7 -> stage_8 (Boss: Gabibbo + 4 carte Lv.3)`. Sconfiggere uno stage sblocca il successivo (`highest_unlocked_stage`); gli stage sbloccati sono ripetibili liberamente per ottenere nuove carte reward (`US-12`). La carta Boss `gabibbo` ha stats 2x/3x rispetto alle Lv.3 e `obtainable: false`.
- **Persistenza Crash-Safe (`US-25`)**: stato attivo persistito ad ogni transizione FSM su `duels-redis` (AOF attivo) + checkpoint cifrato in `duels.db`, recuperabile via `GET /duels/active`.

---

## 3. Regole per Modifiche, OpenAPI & Test

- Ogni modifica a endpoint/payload deve restare sincronizzata tra codice FastAPI, [docs/api-contracts.md](./docs/api-contracts.md) e [docs/openapi/](./docs/openapi/).
- Ogni nuovo endpoint deve avere test unitari (`./src/backend/<service>/tests/unit/`), test Bruno component `2xx` + `4xx` (`./src/backend/<service>/tests/component/`) e copertura nei test di integrazione (`./tests/integration/`).
- I test di integrazione (`./tests/integration/`) e di sistema (`./tests/system/`) restano nella root `./tests/`; usa `./scripts/run_tests.sh` per eseguire test dal singolo servizio/componente fino all'intera pipeline CI (`unit-tests` prima, `security-checks` dopo).
- Prima di concludere qualsiasi attività sul codice, verifica sempre `uv run ruff check .`, `uv run ruff format --check .`, `uv run python -m pytest`, `uv run python -m bandit -r src/backend/*/app -ll -ii` e la coerenza con i requisiti in [docs_blob/](./docs_blob/).
- **Commit per ogni implementazione**: dopo ogni singola implementazione verificata, crea un commit dedicato con un commento chiaro che descrive esattamente cosa è stato fatto, lasciando eseguire l'hook [.githooks/pre-commit](./.githooks/pre-commit) (`ruff check` + `ruff format --check`, mai `--no-verify`).

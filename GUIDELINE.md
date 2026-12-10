# GUIDELINE.md — Manuale Sviluppatori Monster Tamers (Gruppo MESA)

Linee guida operative e tecniche ufficiali per il team (**Enrico, Simone, Mario, Antonio**) per sviluppare in modo uniforme il progetto **ASE 2026/2027 — Monster Tamers**.

---

## 1. Architettura & Ownership dei Microservizi

| Servizio | Path | Porta (HTTPS) | Datastore dedicato | Owner | Responsabilità |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Gateway** | `src/backend/gateway` | `8443` (`localhost:8443`) | Nessuno (stateless) | **Antonio** | Unico entry point pubblico. Verifica firma JWT `RS256` + revoca su `login`, rate limiting, routing verso servizi interni, espone `GET /internal/logs` per il pull del `logger`. |
| **Registration** | `src/backend/registration` | `8001` (interna) | `SQLite` (`registration/db`) + `Redis` (`registration-redis`) | **Simone** | Registrazione utenti, Argon2id + pepper, cifratura dati utente con chiave per-utente derivata da password, Bloom Filter username, verifica credenziali per `login`, buffer eventi `GET /internal/logs`. |
| **Login** | `src/backend/login` | `8002` (interna) | `Redis` (`login-redis`) | **Simone** | OAuth2 Password Grant (`POST /token`), cache Bloom Filter da `registration`, verifica credenziali su `registration` se BF positivo, emissione JWT `RS256`, revoca `jti` su Redis, JWKS, `GET /internal/logs`. |
| **Cards & Team** | `src/backend/cards_team` | `8003` (interna) | `SQLite` (`cards_team/db`) + avatar | **Enrico** | Catalogo 20 carte (`cards/catalog.json` + immagini), fazione `DX`/`SX` + 5 starter Lv.1, avatar (US-04), collezione e storico carte, validazione team da 5 carte, aggiornamento reward/stats per `duels`, `GET /internal/logs`. |
| **Duels** | `src/backend/duels` | `8004` (interna) | `Redis` AOF (`duels-redis`) + `SQLite` (`duels/db`) | **Enrico** | Campagna lineare di scontri (`stage_1`..`stage_7` + `stage_8` Boss), ripetizione scontri sbloccati, FSM duelli con fuga `ESCAPE` assicurata, faction bonus di tavolo, snapshot JSON per UI, persistenza crash-safe su Redis AOF + checkpoint SQLite (US-25), storico su SQLite, `GET /internal/logs`. |
| **Logger** | `src/backend/logger` | `8005` (interna) | `MongoDB` (`logger-mongo`) | **Mario** | Polling periodico (**pull**) ogni `5s` su `GET /internal/logs` dei servizi (`gateway`, `registration`, `login`, `cards_team`, `duels`), sanitizzazione e salvataggio su MongoDB, query audit `GET /logs`. |
| **Frontend** | `src/frontend` | `4173` (standalone) | Nessuno | **Enrico** (+ supporto team) | SvelteKit 5 + TypeScript. Container Docker **fuori** dalla rete Compose backend; chiama **solo** `https://localhost:8443` (Gateway). |

- **Infrastruttura condivisa, Segreti & Docker Compose (`scripts/generate_secrets.*`, `secrets/`, `compose.yaml`)**: **Mario**.

### Regole Architetturali Anti-Smells (Vincolanti)
1. **NO Shared Database**: ogni servizio accede solo al proprio SQLite / Redis / MongoDB.
2. **NO Dipendenze Cicliche (DAG Aciclico)**:
   - `frontend` $\rightarrow$ `gateway`
   - `gateway` $\rightarrow$ `{registration, login, cards_team, duels}` (il Gateway **non** inoltra richieste verso `logger`, così non si crea ciclo con il pull di `logger`)
   - `login` $\rightarrow$ `registration` (mai viceversa)
   - `duels` $\rightarrow$ `cards_team` (mai viceversa)
   - `logger` $\rightarrow$ `{gateway, registration, login, cards_team, duels}` (**solo pull periodico** su `GET /internal/logs`; nessun servizio chiama mai `logger`)
3. **Backend Autosuffciente**: `docker compose up` deve avviare tutto il backend funzionante indipendentemente dal container `frontend`.

---

## 2. Stack Tecnologico Comune (Versioni Bloccate e NON Aggiornabili)

Tutti i microservizi backend devono usare **esattamente** queste versioni bloccate con `==` (verificate per Python `3.12`). È **vietato** usare `>=`, `^`, `~=` o aggiornare singoli pacchetti senza allineare tutto il team.

### Python 3.12 Backend (`requirements.txt` comune)
```text
fastapi==0.165.1
uvicorn[standard]==0.55.0
pydantic==2.14.4
email-validator==2.4.0
httpx==0.29.0
PyJWT[crypto]==2.15.1
argon2-cffi==25.1.0
cryptography==51.0.0
aiosqlite==0.22.1
redis==8.2.0
pymongo==4.20.2
motor==3.7.1
python-multipart==0.0.34
```

### Tooling di Test & Sicurezza (versioni fisse)
```text
pytest==9.2.0
bandit==1.9.4
pip-audit==2.10.1
locust==2.48.0
ruff==0.17.6
```

### Immagini Docker Base Fisse
- Backend services: `python:3.12.8-slim`
- Redis dedicati: `redis:7.4.1-alpine`
- MongoDB (`logger`): `mongo:8.0.4`
- Frontend: `node:22.11.0-alpine`

**Nota comando Python locale**: usare sempre `uv run python` (o `uv run pytest`, `uv run bandit`, ecc.).

---

## 3. Regola Fondamentale di Stile Codice Python: Pattern Matching (`match ... case`)

Quando si lavorano **dizionari (`dict`) e payload JSON**, è **obbligatorio** usare il costrutto **`match ... case`** di Python 3.12 invece di catene annidate di `if / elif / else` o accessi profondi con chiavi condizionali.

### Esempio Obbligatorio (Azioni Duello / Eventi / Dispatch JSON)
```python
match payload:
    case {"action": "ATTACK", "attacker_instance_id": str(atk_id), "target_slot": int(slot)} if 0 <= slot <= 2:
        return handle_attack(state, atk_id, slot)
    case {"action": "SWAP_CARD", "out_instance_id": str(out_id), "in_instance_id": str(in_id)}:
        return handle_swap(state, out_id, in_id)
    case {"action": "CHOOSE_CARD", "in_instance_id": str(in_id)}:
        return handle_replacement(state, in_id)
    case {"action": "ESCAPE"}:
        return handle_escape(state)
    case _:
        raise InvalidActionError("Unsupported or malformed action payload.")
```
Lo stesso approccio va usato per:
- parsing di risposte inter-servizio JSON (`match resp_data: case {"error": ...}: ...`);
- filtraggio e normalizzazione log nel `logger`;
- routing dinamico o mapping di eventi e stati FSM.

---

## 4. Sicurezza Obbligatoria & Crittografia dei Database

1. **Container in User Mode**: ogni `Dockerfile` deve creare ed eseguire il processo come `USER appuser` (`UID/GID 10001`).
2. **HTTPS / TLS su tutte le porte**: tutti i microservizi espongono solo HTTPS via `uvicorn --ssl-certfile ... --ssl-keyfile ...` con certificati firmati dalla CA di progetto (`secrets/ca.crt`). Nessuna porta HTTP in chiaro.
3. **OAuth2 + JWT `RS256` distribuito**:
   - `login` firma i JWT con `secrets/jwt_private.pem`.
   - `gateway` e tutti i servizi interni verificano firma + `exp` localmente con `secrets/jwt_public.pem`.
   - Il `gateway` verifica inoltre su `login` (`GET /internal/sessions/{jti}`) che il token non sia stato revocato su Redis (`logout`, **US-05**).
   - `user_id` va estratto **sempre** da `claims["sub"]` del JWT validato (zero trust su input utente).
   - Endpoint `/internal/*` protetti con header `X-Internal-Service-Token`.
4. **Cifratura Database per Utente (At Rest)**:
   - **`registration/db` (Envelope Encryption legata alla password utente)**:
     - La password è hashata con `Argon2id` + `PEPPER` (solo verifica, mai reversibile).
     - Alla registrazione si genera una **DEK per-utente** random a 256-bit (`AES-256-GCM`), usata per cifrare i dati sensibili dell'utente in `registration.db` (es. `email`, metadati PII).
     - La DEK viene cifrata (*wrapped*) con una **KEK derivata dalla password dell'utente** tramite `PBKDF2-HMAC-SHA256` (`kdf_salt` univoco salvato per utente, 600.000 iterazioni) + segreto applicativo, così la chiave reale di decifratura è sbloccabile con la password dell'utente.
   - **`cards_team/db`, `duels/db` e payload Redis sensibili**:
     - Tutti i record/blob sensibili per utente salvati su SQLite (`cards_team.db`, `duels.db`) e su Redis (`duels-redis`) devono essere cifrati a riposo con **AES-256-GCM** usando una chiave per-utente derivata tramite `HKDF-SHA256(ikm=SERVICE_MASTER_KEY, salt=user_id_bytes)` (oppure con session/envelope key derivata al login e propagata in claim cifrato/contesto sicuro, mantenendo compatibilità con i component test Bruno isolati tramite chiave di test).
     - In questo modo nessun file `.db` copiato dal disco espone dati utente o progressioni in chiaro.
   - **`logger` (MongoDB)**: sanitizza e rimuove eventuali campi sensibili (`password`, `token`, `authorization`, `secret`, `dek`, `kek`) prima di persistere gli eventi.
5. **Input Validation & SQL Safety**:
   - Modelli Pydantic v2 con `model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)`.
   - Whitelist regex `^[a-zA-Z0-9_]{3,24}$` su `username`.
   - Query SQL **esclusivamente parametrizzate** (`?`).
   - Upload avatar (`US-04`): max `2 MiB`, verifica **magic bytes** (`PNG`/`JPEG`), salvataggio con nome UUID.
6. **Analisi Statiche**: `bandit` (zero issue High/Medium), `pip-audit` (zero CVE note), `trivy` / `docker scout` (zero vulnerabilità Critical/High fixabili).

---

## 5. Struttura Standard Servizio, Errori e Logging Pull

### Struttura `src/backend/<service>/`
```text
src/backend/<service>/
├── Dockerfile
├── requirements.txt        # Solo versioni == bloccate da Sezione 2
├── app/
│   ├── main.py             # FastAPI app, /health, /internal/logs, router
│   ├── config.py           # Env & secrets loader (fail-fast)
│   ├── security.py         # JWT RS256, X-Internal-Service-Token, AES-GCM/HKDF/Argon2id
│   ├── log_buffer.py       # Ring-buffer/SQLite locale eventi per pull di logger
│   ├── schemas.py          # Pydantic v2 models (extra="forbid")
│   ├── routes.py           # Endpoints REST
│   ├── service.py          # Business logic pura (match ... case su dict/JSON)
│   └── repository.py       # Accesso DB parametrizzato + cifratura at-rest
├── tests/
│   ├── unit/               # Unit test pytest del singolo servizio
│   └── component/          # Bruno component tests isolati (servizi interni)
└── db/ (o redis/)
```

### Formato Risposte d'Errore Uniforme
```json
{
  "error": {
    "code": "ENCOUNTER_LOCKED",
    "message": "Complete stage_2 before challenging stage_3.",
    "details": { "requested_stage": 3, "highest_unlocked_stage": 2 },
    "request_id": "req-uuid"
  }
}
```

### Meccanismo Pull del `logger`
- Ogni servizio (`gateway`, `registration`, `login`, `cards_team`, `duels`) accumula i propri audit event in un buffer locale thread-safe/async (es. max 1000 eventi con ID/timestamp incrementale) ed espone `GET /internal/logs?since_id=<cursor>&limit=200` protetto da `X-Internal-Service-Token`.
- Il servizio `logger` esegue un background task ogni `5` secondi (configurabile via `POLL_INTERVAL_SECONDS`) che chiama `GET /internal/logs` su ciascun servizio, salva i nuovi eventi su MongoDB e aggiorna il proprio cursore per servizio.

---

## 6. Testing & Workflow Git

- **Unit Tests (`src/backend/<service>/tests/unit/`)**: per singolo servizio (`./scripts/run_tests.sh unit <service>` / `uv run python -m pytest src/backend/<service>/tests/unit`) o completi (`./scripts/run_tests.sh unit all` / `uv run python -m pytest`).
- **Bruno Component Tests (`src/backend/<service>/tests/component/`)**: test isolati per **tutti i 5 servizi interni** (`registration`, `login`, `cards_team`, `duels`, `logger`), eseguibili singolarmente (`./scripts/run_tests.sh component <service>`) o in blocco (`./scripts/run_tests.sh component all`), con almeno 1 caso `2xx` e 1 caso `4xx` per ogni endpoint.
- **Bruno & Pytest Integration Tests (`tests/integration/`)**: flusso completo contro `https://localhost:8443` (Gateway) tramite `./scripts/run_tests.sh integration` (30 richieste Bruno in `tests/integration/bruno/` + `tests/integration/test_gateway_integration.py`).
- **System & Performance Tests (`tests/system/`)**: test offline segreti (`./scripts/run_tests.sh system`), suite live Docker Compose (`./scripts/run_tests.sh system-live`: container non-root/TLS, crash recovery `US-25`, pull `logger` su MongoDB, smoke test Locust) e load test Locust (`tests/system/locust/locustfile.py`) solo contro `https://localhost:8443`.
- **Pipeline CI & Locale**: `./scripts/run_tests.sh pipeline --with-trivy --with-live` e [.github/workflows/ci.yml](./.github/workflows/ci.yml) eseguono in sequenza: `unit-tests` (Ruff + unit/system offline) $\rightarrow$ `security-checks` (`bandit -r src/backend/*/app -ll -ii`, `pip-audit` su `requirements-common.txt` e tutti i servizi, `trivy fs` + `trivy image` sui 6 container backend) $\rightarrow$ `integration-and-system-tests` (Docker Compose live + Bruno + pytest integration + system E2E + Locust smoke).
- **Lint & Formattazione (`Ruff`)**: controllare e formattare sempre il codice Python con `uv run ruff check .` e `uv run ruff format .` (regole condivise in [ruff.toml](./ruff.toml)).
- **Git Pre-Commit Hook**: attivare una sola volta per clone con `git config core.hooksPath .githooks`; ad ogni `git commit` l'hook [.githooks/pre-commit](./.githooks/pre-commit) esegue automaticamente `ruff check` e `ruff format --check` sui file `.py` staged.
- **Git & Commit per ogni implementazione**: mai committare su `main`. Per ogni singola implementazione creare un commit dedicato con un messaggio descrittivo chiaro di quanto svolto. Feature branch $\rightarrow$ PR su `dev` $\rightarrow$ test `docker compose up` $\rightarrow$ merge su `main` entro il **15 Dicembre**, con export aggiornati in `docs/`.

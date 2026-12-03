# GEMINI.md — Monster Tamers (Gruppo MESA)

Linee guida operative uniformi per il team (**Enrico, Simone, Mario, Antonio**) e per gli assistenti AI usati nello sviluppo del progetto **ASE 2026/2027 — Monster Tamers**.

---

## 1. Architettura & Confini dei Microservizi

L'architettura è composta da **1 API Gateway**, **5 microservizi backend interni**, **datastore isolati per servizio** e **1 frontend standalone**:

| Servizio | Path | Porta (HTTPS) | Datastore dedicato | Owner | Responsabilità |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Gateway** | `src/backend/gateway` | `8443` (esposta su `localhost:8443`) | Nessuno (stateless) | **Antonio** | Unico entry point pubblico per Frontend/Bruno/Locust. Verifica firma JWT + revoca su `login`, rate limiting, routing verso servizi interni, invio log audit a `logger`. |
| **Registration** | `src/backend/registration` | `8001` (interna) | `SQLite` (`registration/db`) + `Redis` (`registration-redis`) | **Simone** | Registrazione utenti, validazione e hashing password (Argon2id + pepper), cifratura `email` a riposo (AES-GCM/Fernet), generazione e servizio del **Bloom Filter** degli username, verifica credenziali su chiamata interna da `login`. |
| **Login** | `src/backend/login` | `8002` (interna) | `Redis` (`login-redis`) | **Simone** | OAuth2 Password Grant (`POST /token`), cache del Bloom Filter ricevuto/aggiornato da `registration`, chiamata di verifica a `registration` se il BF dà positivo, emissione JWT `RS256`, gestione sessioni e revoca (`jti` blacklist su Redis), endpoint JWKS (`GET /.well-known/jwks.json`). |
| **Cards & Team** | `src/backend/cards_team` | `8003` (interna) | `SQLite` (`cards_team/db`) + file avatar locali | **Enrico** | Catalogo ufficiale 20 carte (`cards/catalog.json` + immagini), inizializzazione profilo player (fazione DX/SX, 5 starter Lv.1), upload/download avatar (US-04), collezione carte possedute + storico carte, creazione/modifica/validazione team da 5 carte, assegnazione reward e aggiornamento stats su chiamata interna da `duels`. |
| **Duels** | `src/backend/duels` | `8004` (interna) | `Redis` (`duels-redis`) + `SQLite` (`duels/db`) | **Enrico** | Lista encounter disponibili (difficoltà, avversari, reward rates, escape prob.), macchina a stati duelli (`Setup -> PlayerTurn -> ResolveCombat -> CheckWin/CheckReplacements -> WaitReplacement -> SwitchTurn -> AssignReward -> GameOver`), persistenza stato attivo su Redis (ripresa dopo disconnessione US-25), calcolo vittoria/sconfitta/fuga, salvataggio storico su SQLite, notifica reward/stats a `cards_team`. |
| **Logger** | `src/backend/logger` | `8005` (interna) | `MongoDB` (`logger-mongo`) | **Mario** | Raccolta centralizzata di audit log e telemetry events da tutti i servizi (`POST /logs`), query strutturate di audit per evento/utente/servizio (`GET /logs`). |
| **Frontend** | `src/frontend` | `4173` / `3000` (container separato) | Nessuno | **Enrico** (+ supporto team) | SvelteKit 5 + TypeScript. Gira come container Docker **fuori** dalla rete Docker Compose del backend; comunica **esclusivamente** con `https://localhost:8443` (Gateway). Nessuna business logic lato client. |

### Regole Architetturali Anti-Smells (Vincolanti)
1. **NO Shared Database**: nessun servizio può leggere o scrivere direttamente il DB SQLite, il Redis o il MongoDB di un altro servizio. Ogni comunicazione avviene solo via HTTPS REST.
2. **NO Dipendenze Cicliche**: il grafo delle chiamate inter-servizio deve restare un **DAG aciclico**:
   - `frontend` $\rightarrow$ `gateway`
   - `gateway` $\rightarrow$ `{registration, login, cards_team, duels, logger}`
   - `login` $\rightarrow$ `registration` (mai viceversa)
   - `duels` $\rightarrow$ `cards_team` (mai viceversa)
   - `{gateway, registration, login, cards_team, duels}` $\rightarrow$ `logger` (`logger` non chiama **nessun** servizio)
3. **Backend Autosuffciente**: `docker compose up` deve avviare tutto il backend funzionante indipendentemente dal container `frontend`.

---

## 2. Stack Tecnologico & Dipendenze

- **Linguaggio Backend**: Python `3.12`
- **Framework**: `FastAPI` + `Uvicorn` + `Pydantic v2`
- **Client HTTP inter-servizio**: `httpx` (async, con verifica TLS CA self-signed)
- **Auth & Crypto**: `PyJWT[crypto]` (`RS256`), `argon2-cffi`, `cryptography` (`Fernet` / `AESGCM`)
- **Bloom Filter**: `pybloom-live` oppure implementazione deterministica pura (bitarray + `hashlib.sha256` salted/seeded) serializzabile in base64 per il trasferimento REST tra `registration` e `login`.
- **Datastore Clients**: `aiosqlite` (o `sqlite3`), `redis` (async `redis.asyncio`), `motor` / `pymongo`.
- **Dipendenze Pin-nate**: ogni microservizio ha il proprio `requirements.txt` con versioni **esatte** (`==`), es. `fastapi==0.115.6`. È **vietato** usare `>=` o lasciare pacchetti senza versione.
- **Comandi Python locali**: usare sempre `uv run python` (o `uv`) per eseguire script, test o utility locali.

---

## 3. Regole di Sicurezza Obbligatorie

1. **Container in User Mode**: ogni `Dockerfile` deve creare e usare un utente non-root (`USER appuser`, UID/GID `10001`). Nessun container può girare come `root`.
2. **HTTPS / TLS su tutti gli endpoint**:
   - Ogni microservizio espone **solo HTTPS** tramite `uvicorn` (`--ssl-certfile`, `--ssl-keyfile`) usando certificati self-signed firmati dalla CA interna di progetto (`secrets/ca.crt`).
   - Nessuna porta HTTP in chiaro deve essere usata tra i container.
   - I file in `secrets/` non vanno **mai** committati su Git; vanno generati tramite script documentato nel `README.md`.
3. **Autenticazione & Autorizzazione (OAuth2 + JWT RS256)**:
   - Token ottenuto tramite `POST /auth/token` (sul Gateway -> `POST /token` su `login`, formato `application/x-www-form-urlencoded` compatibile OAuth2 `username` & `password`).
   - Claims minimi del JWT Access Token:
     ```json
     {
       "sub": "<user_id_uuid>",
       "username": "<username>",
       "jti": "<token_uuid>",
       "iat": 1733250000,
       "exp": 1733251800,
       "token_type": "access"
     }
     ```
   - **Validazione distribuita**: `gateway`, `cards_team`, `duels`, `logger` (e `registration` su rotte interne protette o mTLS/internal token) validano firma `RS256` ed `exp` localmente usando `secrets/jwt_public.pem` (o JWKS). Il `gateway` verifica inoltre su `login` che il `jti` non sia stato revocato (`logout`).
   - **Zero Trust sull'Identity**: `user_id` va **sempre** estratto dal JWT verificato (`claims["sub"]`), mai da parametri URL o payload forniti dall'utente (prevenzione IDOR).
   - **Chiamate Service-to-Service interne** (es. `duels -> cards_team`, `login -> registration`): protette con `X-Internal-Service-Token` (secret condiviso da env/file montato in `/run/secrets/` o `secrets/`, mai hardcoded) oltre al trasporto HTTPS TLS.
4. **Protezione Dati a Riposo & Sanitizzazione Input**:
   - Password: hash `Argon2id` + `PEPPER` da secret/env. Mai loggare password o token!
   - `email` (in `registration/db`): cifrata a riposo con `Fernet`/`AES-GCM` usando chiave da secret/env (`DATA_ENCRYPTION_KEY`).
   - Input Pydantic rigorosi: `model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)`, regex whitelist su `username` (`^[a-zA-Z0-9_]{3,24}$`), limiti di lunghezza su tutte le stringhe, query SQL **esclusivamente parametrizzate** (`?`), zero string concatenation nelle query.
   - Upload avatar (`US-04`): verifica dimensione max `2 MiB`, verifica magic bytes (`PNG`/`JPEG`, non fidarsi solo di `Content-Type` o estensione), salvataggio con nome UUID rigoroso fuori da path eseguibili.
5. **Analisi Statiche & Vulnerabilità**:
   - Il codice deve passare `bandit` (zero issue High/Medium non motivati) e `pip-audit` (zero CVE note).
   - Le immagini Docker devono avere **0 vulnerabilità Critical o High fixabili** (`trivy` / `docker scout`).

---

## 4. Convenzioni REST, Struttura Cartelle e Errori

### Struttura Interna Standard di un Microservizio (`src/backend/<service>/`)
```text
src/backend/<service>/
├── Dockerfile              # Non-root user, python:3.12-slim
├── requirements.txt        # Versioni ESATTE (==)
├── app/
│   ├── main.py             # FastAPI app, lifespan, /health, router mounting
│   ├── config.py           # Env & secrets loader (fail-fast se mancanti)
│   ├── security.py         # JWT verification, internal auth, crypto helpers
│   ├── schemas.py          # Pydantic v2 request/response models (extra="forbid")
│   ├── routes.py           # Endpoints REST (o sottocartella routers/)
│   ├── service.py          # Business logic pura (unit-testabile senza HTTP)
│   └── repository.py       # Accesso SQLite / Redis / MongoDB parametrizzato
└── db/ (o redis/)          # Directory volume / init schema
```

### Formato Risposte d'Errore Uniforme
Ogni risposta `4xx` / `5xx` deve rispettare questo schema JSON:
```json
{
  "error": {
    "code": "INVALID_TEAM_SIZE",
    "message": "A valid team must contain exactly 5 owned cards.",
    "details": { "expected": 5, "received": 3 },
    "request_id": "req-uuid"
  }
}
```
Tutti i servizi devono esporre `GET /health` -> `200 OK` `{"status": "ok", "service": "<name>"}` senza autenticazione per Docker healthcheck.

### OpenAPI Alignment
- I contratti ufficiali sono definiti in `docs/api-contracts.md` e `docs/openapi/*.yaml`.
- Quando implementi o modifichi un endpoint, aggiorna `docs/openapi/<service>.yaml` esportando lo schema FastAPI e verifica la coerenza con il Gateway.

---

## 5. Convenzioni Testing & CI

1. **Unit Tests (`tests/unit/<service>/`)**: `pytest` sulla business logic (`service.py`, FSM duelli, validazione team, calcolo danno, Bloom Filter, crypto).
2. **Bruno Component Tests (`tests/bruno/components/<service>/`)**:
   - Obbligatori per **tutti** i 5 servizi interni (`registration`, `login`, `cards_team`, `duels`, `logger`) — il corso richiede almeno 3 servizi interni con >= 1 test `2xx` (valido) e >= 1 test `4xx` (invalido) per **ogni** endpoint.
   - Devono poter girare puntando direttamente alla porta HTTPS del singolo servizio (usando eventuale stub/env o token RS256 di test).
3. **Bruno Integration Tests (`tests/bruno/integration/`)**:
   - Flusso end-to-end completo contro il **Gateway** (`https://localhost:8443`):
     Registrazione -> Login -> Scelta Fazione -> Ricezione 5 starter -> Creazione/Validazione Team -> Avvio Encounter -> Turni (Attack/Swap/Abandon) -> Ripresa sessione (US-25) -> Fine Encounter & Reward -> Verifica Collezione & Encounter History -> Logout & Token Revocato (US-05).
4. **Locust Performance Tests (`tests/locust/locustfile.py`)**:
   - Colpiscono **solo** il Gateway (`https://localhost:8443`), coprendo le operazioni principali (`login`, `catalog`, `collection`, `team`, `encounter`).
5. **Esportazione Deliverable in `docs/`**:
   - Prima del merge su `main`, esportare collezioni Bruno JSON in `docs/bruno/`, copiare `locustfile.py` in `docs/locust/`, copiare i workflow YAML in `docs/ci/`, e verificare tutti i file `docs/openapi/*.yaml`.

---

## 6. Workflow Git di Gruppo

- **Non committare direttamente su `main`**.
- Lavorare su branch per feature/servizio (es. `feat/registration-bloom-filter`, `feat/duels-fsm`), aprire PR verso `dev`, testare l'integrazione completa con `docker compose up`, e poi fare merge di `dev` su `main`.
- Alla consegna (`15 Dicembre`), tutto il codice, `README.md`, `docs/` e i test devono essere allineati e presenti sul branch `main`.

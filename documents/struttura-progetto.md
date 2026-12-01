# Struttura del Progetto Mesa-Dictator

## 1. Sintesi dell'Esplorazione (Cosa fa il progetto)

Dall'analisi incrociata delle cartelle esistenti (`cards/`, `common/`, `documents/`, `frontend/`, `scripts/`, `secrets/`), dei file decisionali (`dettagli-definiti.md`, `dettagli-aperti.md`), del [README.md](file:///home/mario/Github/Mesa-Dictator/README.md) e di tutto il materiale didattico del corso di **Advanced Software Engineering (ASE)** (Lab 1–10, Slide 1–14 e [Towards_the_Deadline_2026-27.pdf](file:///home/mario/Github/Mesa-Dictator/documents/Towards_the_Deadline_2026-27.pdf)) emerge la struttura definitiva del progetto:

1. **Dominio del Progetto (`documents/` + `cards/`)**:
   - **Mesa-Dictator** è l'implementazione del progetto finale per il corso di *Advanced Software Engineering (ASE)* ([functional_requirements_updated.pdf](file:///home/mario/Github/Mesa-Dictator/documents/functional_requirements_updated.pdf) e [project-kickoff-updated.pdf](file:///home/mario/Github/Mesa-Dictator/documents/project-kickoff-updated.pdf)), basato sulle specifiche **"Monster Tamers"**.
   - Le carte collezionabili sono **21 carte totali** (**20 dittatori regolari** bilanciati `10 DX` / `10 SX`, le cui bozze `.json`/`.png` sono presenti in `cards/level-1..3/`, + **1 carta speciale finale neutrale: Gabibbo**, dedicata al finale del gioco), con **21 ritratti `388x515`** già presenti in `cards/img/`, così ripartiti ([Progetto-ase-gruppo-MESA.pdf](file:///home/mario/Github/Mesa-Dictator/documents/Progetto-ase-gruppo-MESA.pdf) e [dettagli-definiti.md](file:///home/mario/Github/Mesa-Dictator/dettagli-definiti.md)):
     - **Livello / Rarità**: `Level 1` (**10 carte**, cornice verde: 5 `DX` Pinochet, Duvalier, Marcos, Mobutu, Salazar; 5 `SX` Ceaușescu, Gheddafi, Milošević, Menghistu, Tito), `Level 2` (**6 carte**, cornice blu: 3 `DX` Franco, Idi Amin, Saddam Hussein; 3 `SX` Fidel Castro, Kim Il-sung, Pol Pot), `Level 3` (**4 carte**, cornice oro: 2 `DX` Hitler, Mussolini; 2 `SX` Stalin, Mao Zedong) e **1 carta speciale finale** neutrale (**Gabibbo**).
     - **Fazione politica (`US-08`, `US-06`)**: Destra (`DX` / `Right`, 10 carte regolari) o Sinistra (`SX` / `Left`, 10 carte regolari) — al primo login (o in registrazione) il giocatore sceglie la fazione (**US-08**) e riceve uno **starter pack di 5 carte di solo `Level 1`** della fazione scelta (**US-06**); la fazione applica inoltre un **bonus di fazione** alle carte della stessa fazione (`+5% Attacco` per `DX`, `+5% Difesa` per `SX`, sommato al `Carisma`).
     - **Statistiche di combattimento (`US-11`)**: `Vita` (HP), `Attacco`, `Difesa` (range `10–25` per `Level 1`, `25–75` per `Level 2`, `75–100` per `Level 3`) e `Carisma` (potenziamento alle carte in gioco: `0–5%` `Level 1`, `5–10%` `Level 2`, `10–20%` `Level 3`), più `Paese` e **4 Abilità passive esclusive `Level 3`** (*Propaganda Radiofonica*, *Fascio Littorio*, *Nessun Passo Indietro - Ordine 227*, *Guerra di Popolo*). I valori delle statistiche vengono generati/renderizzati dinamicamente nel frontend nei rispettivi range senza rigenerare i PNG bozza.
   - **Core Loop di Gioco & Macchina a Stati Finiti** ([acceptance-criteria.pdf](file:///home/mario/Github/Mesa-Dictator/documents/acceptance-criteria.pdf), [project-backlog.pdf](file:///home/mario/Github/Mesa-Dictator/documents/project-backlog.pdf) e [game_fsm.txt](file:///home/mario/Github/Mesa-Dictator/documents/game_core_state_machine/game_fsm.txt)):
     - Registrazione/Login con sessione protetta da **OAuth2 + JWT** (**US-01..05**).
     - Consultazione del **Catalogo globale** e della **Collezione personale** (**US-09..11**).
     - **Team Building** con validazione rigorosa di **esattamente 5 carte possedute senza duplicati** (**US-14..16**).
     - **Scontri PvE a turni (Encounters)**: scelta dello scontro (`Easy`/`Medium`/`Hard`, **US-17**), schieramento di **3 carte in campo + 2 in riserva (`3 + 2` valido sia per il giocatore sia per l'IA)** (**US-18**), transizioni governate dalla FSM (`Setup -> PlayerTurn -> ResolveCombat -> CheckWin -> CheckReplacements -> WaitReplacement -> SwitchTurn -> AssignReward -> GameOver`) con azioni `attack`, `swap`, `choose-card` (subentro dopo KO) ed `escape`/`abandon` (**US-21, US-22**), salvataggio dello stato a ogni turno per **crash recovery** (**US-25**), vittoria immediata quando tutte e 5 le carte avversarie scendono a `0 HP` (**US-19**), riscatto carta premio pesata sulla difficoltà (**US-12, US-20**) e **Storico match con statistiche** (**US-23, US-24**).
     - Le storie **US-07**, **US-13**, **US-26** e **US-27** sono marcate come `NOT SUPPORTED` in [acceptance-criteria.pdf](file:///home/mario/Github/Mesa-Dictator/documents/acceptance-criteria.pdf).

2. **Architettura Backend Finale a 5 Microservizi (`FastAPI + Gunicorn TLS`, Database-per-Service)**:
   - Definita in dettaglio in [rotte-api.md](file:///home/mario/Github/Mesa-Dictator/documents/rotte-API/rotte-api.md) e illustrata in [macro-architettura.png](file:///home/mario/Github/Mesa-Dictator/documents/architetture/macro-architettura/macro-architettura.png) *(le bozze storiche precedenti su monolite e autenticazione sono conservate in `documents/altro/`)*:
     1. **`api-gtw`** (*Stateless*): unico punto di ingresso HTTPS esposto per il frontend (`localhost:5005`), verifica/propaga JWT `RS256`, rate limiting, payload cap (`413`) e routing asincrono con timeout + Circuit Breaker.
     2. **`auth`** (`register + login + session/profile` — **SQLite dedicato `auth.db`**): unifica registrazione utente (`hashlib.scrypt`), OAuth2/JWT `RS256` (login, logout, refresh, introspection), tabella SQLite `revoked_tokens` (nessun Redis), profilo e avatar.
     3. **`game-core`** (`gamelogic + collection + teams` — **SQLite dedicato `game_core.db`**): catalogo delle 21 carte (20 dittatori regolari + Gabibbo finale) e immagini, collezione personale, starter pack `Right`/`Left` di 5 carte `Level 1`, estrazione pesata reward, gestione/validazione team di 5 carte possedute **e motore delle regole / macchina a stati finiti di combattimento (`game_fsm`)** (calcolo danni, `Carisma`, bonus di fazione, abilità passive `Level 3` e mosse IA).
     4. **`battle`** (`encounter + history` — **SQLite dedicato `battle.db`**): orchestrazione della sessione d'incontro PvE, persistenza stato turno-per-turno per crash recovery (**US-25**) delegando a `game-core` la validazione del team, i passi `game_fsm` e l'assegnazione del reward, più archivio immutabile degli scontri conclusi e statistiche match/giocatore (**US-23, US-24**).
     5. **`log-service`** (*Centralized Audit & Event Logging* — **PostgreSQL dedicato `postgres-logs`**): raccoglie in modo asincrono non bloccante (`BackgroundTasks` HTTPS `POST /internal/logs`) gli eventi di sicurezza, dominio ed errori emessi dagli altri 4 microservizi, persistendoli su container PostgreSQL 16 isolato in TLS.
   - **Nessun `db-manager` e nessun `redis`**: ogni microservizio stateful possiede e gestisce esclusivamente il proprio database dedicato (*Database-per-Service*, con cifratura applicativa `Fernet` at-rest).

3. **Stato Attuale di `cards/`, `common/`, `scripts/`, `secrets/` e `frontend/`**:
   - In `cards/` sono presenti le **20 carte regolari** divise per livello in `cards/level-1/` (**10 coppie** `.json`/`.png`, inclusi `menghistu` e `tito`), `cards/level-2/` (**6 coppie** `.json`/`.png`) e `cards/level-3/` (**4 coppie** `.json`/`.png`), i **21 ritratti** in `cards/img/` (inclusi `tito.jpeg` e `gabibbo-militare-resized.jpeg`), le cornici SVG/PNG in `cards/assets/frames/` (inclusa la variante rossa), i simboli in `cards/assets/symbols/` (`DX`/`SX` + `symbol-BS.svg`) e il template [card-template.cct](file:///home/mario/Github/Mesa-Dictator/cards/assets/card-template.cct).
   - I moduli condivisi in **`common/`** ([secure.py](file:///home/mario/Github/Mesa-Dictator/common/secure.py), [https_client.py](file:///home/mario/Github/Mesa-Dictator/common/https_client.py), [encryption.py](file:///home/mario/Github/Mesa-Dictator/common/encryption.py), [log_client.py](file:///home/mario/Github/Mesa-Dictator/common/log_client.py), [__init__.py](file:///home/mario/Github/Mesa-Dictator/common/__init__.py) + [README.md](file:///home/mario/Github/Mesa-Dictator/common/README.md)) e lo script **`scripts/make-secrets.sh`** ([make-secrets.sh](file:///home/mario/Github/Mesa-Dictator/scripts/make-secrets.sh) + [scripts/README.md](file:///home/mario/Github/Mesa-Dictator/scripts/README.md), con certificati e chiavi già generati localmente in `secrets/`) sono **già implementati e presenti** nel repository.
   - In `frontend/` è presente lo scaffolding base **SvelteKit 3 (`@sveltejs/kit ^3.0.0`) + Svelte 5 (`^5.57.1` Runes) + TypeScript 6 + Vite 8** ([package.json](file:///home/mario/Github/Mesa-Dictator/frontend/package.json), [vite.config.ts](file:///home/mario/Github/Mesa-Dictator/frontend/vite.config.ts), [+layout.svelte](file:///home/mario/Github/Mesa-Dictator/frontend/src/routes/+layout.svelte), [+page.svelte](file:///home/mario/Github/Mesa-Dictator/frontend/src/routes/+page.svelte)). Come richiesto da [functional_requirements_updated.pdf](file:///home/mario/Github/Mesa-Dictator/documents/functional_requirements_updated.pdf), il frontend girerà in un container Docker standalone **esterno** alla rete Docker Compose del backend, comunicando esclusivamente con `api-gtw` su HTTPS (`https://localhost:5005`).

---

## 2. Albero Attuale della Codebase (Stato Esistente)

```text
Mesa-Dictator/
├── .gitignore
├── README.md
├── dettagli-aperti.md
├── dettagli-definiti.md
├── cards/
│   ├── assets/
│   │   ├── card-template.cct
│   │   ├── frames/
│   │   │   ├── angular_pokemon_frame.png
│   │   │   ├── angular_pokemon_frame.svg
│   │   │   ├── angular_pokemon_frame_blue.png
│   │   │   ├── angular_pokemon_frame_blue.svg
│   │   │   ├── angular_pokemon_frame_green.png
│   │   │   ├── angular_pokemon_frame_green.svg
│   │   │   ├── angular_pokemon_frame_red.png
│   │   │   └── angular_pokemon_frame_red.svg
│   │   └── symbols/
│   │       ├── symbol-BS.svg
│   │       ├── symbol-level-1-DX.svg
│   │       ├── symbol-level-1-SX.svg
│   │       ├── symbol-level-2-DX.svg
│   │       ├── symbol-level-2-SX.svg
│   │       ├── symbol-level-3-DX.svg
│   │       └── symbol-level-3-SX.svg
│   ├── img/                                 # 21 ritratti JPEG (20 dittatori + Gabibbo)
│   │   ├── castro.jpeg
│   │   ├── ceausescu.jpeg
│   │   ├── duvalier.jpeg
│   │   ├── franco.jpeg
│   │   ├── gabibbo-militare-resized.jpeg
│   │   ├── gheddafi.jpeg
│   │   ├── hitler.jpeg
│   │   ├── idi_amin.jpeg
│   │   ├── kim_il_sung.jpeg
│   │   ├── mao_zedong.jpeg
│   │   ├── marcos.jpeg
│   │   ├── mengistu.jpeg
│   │   ├── milosevic.jpeg
│   │   ├── mobutu.jpeg
│   │   ├── mussolini.jpeg
│   │   ├── pinochet.jpeg
│   │   ├── pol_pot.jpeg
│   │   ├── saddam_hussein.jpeg
│   │   ├── salazar.jpeg
│   │   ├── stalin.jpeg
│   │   └── tito.jpeg
│   ├── level-1/                             # 10 carte Level 1 (JSON + PNG)
│   │   ├── card-augusto-pinochet-bozza.{json,png}
│   │   ├── card-ceausescu-bozza.{json,png}
│   │   ├── card-duvalier-bozza.{json,png}
│   │   ├── card-ferdinand-marcos-bozza.{json,png}
│   │   ├── card-gheddafi-bozza.{json,png}
│   │   ├── card-menghistu-bozza.{json,png}
│   │   ├── card-milosevic-bozza.{json,png}
│   │   ├── card-mobutu-bozza.{json,png}
│   │   ├── card-salazar-bozza.{json,png}
│   │   └── card-tito-bozza.{json,png}
│   ├── level-2/                             # 6 carte Level 2 (JSON + PNG)
│   │   ├── card-fidel-castro-bozza.{json,png}
│   │   ├── card-francisco-franco-bozza.{json,png}
│   │   ├── card-idi-amin-bozza.{json,png}
│   │   ├── card-kim-il-sung-bozza.{json,png}
│   │   ├── card-pol-pot-bozza.{json,png}
│   │   └── card-saddam-hussein-bozza.{json,png}
│   └── level-3/                             # 4 carte Level 3 (JSON + PNG)
│       ├── card-adolf-hitler-bozza.{json,png}
│       ├── card-benito-mussolini-bozza.{json,png}
│       ├── card-iosif-stalin-bozza.{json,png}
│       └── card-mao-zedong-bozza.{json,png}
├── common/
│   ├── README.md
│   ├── __init__.py
│   ├── encryption.py
│   ├── https_client.py
│   ├── log_client.py
│   └── secure.py
├── documents/
│   ├── Progetto-ase-gruppo-MESA.pdf
│   ├── Towards_the_Deadline_2026-27.pdf
│   ├── acceptance-criteria.pdf
│   ├── functional_requirements_updated.pdf
│   ├── project-backlog.pdf
│   ├── project-kickoff-updated.pdf
│   ├── struttura-progetto.md
│   ├── struttura-progetto.pdf
│   ├── altro/
│   │   ├── Bozza-architettura-monolite.{drawio,png}
│   │   ├── Monster_Tamers_Backlog.ods
│   │   ├── Monster_Tamers_Backlog_1.xlsx
│   │   ├── bozza-1-Architettura-auth.{drawio,png}
│   │   └── bozza-2-Architettura-auth.{drawio,png}
│   ├── architetture/
│   │   └── macro-architettura/
│   │       ├── macro-architettura.dot
│   │       ├── macro-architettura.drawio
│   │       ├── macro-architettura.pdf
│   │       ├── macro-architettura.png
│   │       └── macro-architettura.svg
│   ├── game_core_state_machine/
│   │   ├── game_fsm.png
│   │   └── game_fsm.txt
│   └── rotte-API/
│       ├── rotte-api.md
│       └── rotte-api.pdf
├── frontend/
│   ├── .gitignore
│   ├── .npmrc
│   ├── .vscode/
│   │   └── extensions.json
│   ├── README.md
│   ├── package-lock.json
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   ├── src/
│   │   ├── app.d.ts
│   │   ├── app.html
│   │   ├── lib/
│   │   │   ├── index.ts
│   │   │   └── assets/
│   │   │       └── favicon.svg
│   │   └── routes/
│   │       ├── +layout.svelte
│   │       └── +page.svelte
│   └── static/
│       └── robots.txt
├── scripts/
│   ├── README.md
│   └── make-secrets.sh
└── secrets/                                 # Generata localmente da scripts/make-secrets.sh (esclusa da git eccetto .gitkeep)
    ├── .gitkeep
    ├── api-gtw.{crt,key}
    ├── auth.{crt,key}
    ├── battle.{crt,key}
    ├── ca-bundle.pem
    ├── data_key
    ├── game-core.{crt,key}
    ├── jwt_private.pem
    ├── jwt_public.pem
    ├── log-service.{crt,key}
    ├── postgres-logs.{crt,key}
    ├── postgres_password
    └── service-stub.{crt,key}
```

---

## 3. Convenzioni Tecniche, Pattern e Requisiti dal Corso ASE (Lab 1–10 & Slide 1–14)

L'allineamento con i laboratori (1–10), le slide teoriche (1–14) e le decisioni definitive del gruppo stabilisce le convenzioni seguenti per l'implementazione:

### 3.1 Stack Microservizi, Convenzioni FastAPI + Gunicorn & Docker (Lab 3, 4, 5, 8, 9)
- **Framework, ASGI Server e Convenzione Entry-Point**: **FastAPI** (`fastapi==...`, `uvicorn[standard]==...`, `gunicorn==...`, `pydantic==...` bloccati con `==` in ogni `requirements.txt`), con entry-point **`main.py`** nella radice di ciascun microservizio (`app = FastAPI(...)`), servito in produzione tramite **Gunicorn** con worker ASGI (`UvicornWorker`) sulla porta interna **`5005`**, separando le rotte HTTP (`main.py` / `routes/`) dalla business logic pura (moduli testabili in isolamento senza FastAPI) e dal layer di persistenza dedicato.
- **Formato Errori & OpenAPI**:
  - Contratto **`openapi.yaml`** (`3.1.0` con `additionalProperties: false`, `operationId`, esempi `2xx`/`4xx`/`5xx`) generato dal codice FastAPI ed esportato/validato in CI in ciascun microservizio e in `docs/openapi/`.
  - Exception handler globale su `RequestValidationError` e `HTTPException` per restituire risposte di errore uniformi `{"error": "<code>", "message": "<text>"}` (convertendo i `422 Unprocessable Entity` di default di FastAPI in `400` compatibili con le suite Bruno).
- **`Dockerfile` Hardened & `.dockerignore`**:
  - Immagine base **`FROM python:3.12-slim`**, ottimizzazione layer (`COPY requirements.txt .` + `RUN pip install --no-cache-dir -r requirements.txt` prima di `COPY . .`).
  - Esecuzione in **user mode (non-root)** per soddisfare Trivy (`DS-0002`) e il *Least Privilege Principle*: `RUN useradd --system --uid 10001 --no-create-home app` e `USER app`.
  - Avvio ASGI+TLS in exec-form:
    `CMD ["gunicorn", "main:app", "-k", "uvicorn.workers.UvicornWorker", "--workers", "2", "--bind", "0.0.0.0:5005", "--certfile=/run/secrets/cert", "--keyfile=/run/secrets/key"]`.
  - Ogni microservizio possiede il proprio **`.dockerignore`** (escludendo `.git`, `.venv/`, `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `.env`, `data/`, `tests/`, `secrets/`).
- **`compose.yaml`, Persistenza Dedicata & Healthcheck**:
  - File **`compose.yaml`** nella root del progetto: **solo `api-gtw`** espone `ports:` verso l'host (`localhost:5005`). I restanti 4 servizi (`auth`, `game-core`, `battle`, `log-service`) e `postgres-logs` comunicano esclusivamente nella rete Docker Compose interna tramite **service name** (`https://<service>:5005` e `postgres-logs:5432` in TLS).
  - Poiché `python:3.12-slim` non include `curl`, gli healthcheck dei 5 container Python usano `python -c` tramite YAML anchor (`x-health: &health`) con `ssl.create_default_context(cafile='/run/secrets/ca')`, combinati con `depends_on: condition: service_healthy`.
  - **Database-per-Service (Zero DB Manager, Zero Redis)**:
    - `auth` monta il proprio volume isolato `auth_data` (`/app/data/auth.db`, SQLite in `PRAGMA journal_mode=WAL`).
    - `game-core` monta il proprio volume isolato `game_core_data` (`/app/data/game_core.db`, SQLite in `WAL` mode).
    - `battle` monta il proprio volume isolato `battle_data` (`/app/data/battle.db`, SQLite in `WAL` mode).
    - `log-service` si collega in esclusiva a `postgres-logs` (`image: postgres:16-alpine`), eseguito come utente non-root `USER postgres`, con `ssl=on`, certificato/chiave server dedicati, password letta da `/run/secrets/postgres_password`, volume isolato `postgres_logs_data` ed healthcheck `pg_isready`.

### 3.2 Data Security, Hardening & Access Security (Lab 8 & Lab 10)
- **Segreti e Certificati (`scripts/make-secrets.sh` + `secrets/` + Docker Secrets)**:
  - **Nessun segreto committato nel repository** (`secrets/` in `.gitignore`, generato da `scripts/make-secrets.sh` localmente e nei runner CI).
  - Lo script genera:
    1. Certificati X.509 self-signed per ciascuno dei **7 componenti** (i 5 microservizi `api-gtw`, `auth`, `game-core`, `battle`, `log-service` + `postgres-logs` + `service-stub` per i component test in HTTPS) con estensione obbligatoria `subjectAltName=DNS:<service>,DNS:localhost,IP:127.0.0.1`, più il trust store condiviso `ca-bundle.pem`.
    2. Coppia RSA 2048-bit `jwt_private.pem` / `jwt_public.pem` per firma asimmetrica JWT **`RS256`**.
    3. `postgres_password` (credenziali PostgreSQL per `log-service`) e `data_key` (chiave simmetrica URL-safe base64 per **`Fernet`**).
    4. `chmod 644 secrets/*` (con ownership/permessi compatibili per `uid 10001` e `postgres`) affinché i container non-root possano leggere `/run/secrets/*` montati come **Docker Secrets** nel `compose.yaml` (mai tramite variabili d'ambiente).
- **Hardening Applicativo (`common/secure.py`)**:
  - Presente in `common/secure.py` (copiato nei build context Docker dei servizi) e configurato su ogni `FastAPI` app tramite `harden(app)`:
    - Limite dimensione payload (`MAX_CONTENT_LENGTH = 10_000` -> `413 payload_too_large` via ASGI middleware sul `Content-Length` e sul body stream).
    - Schemi **Pydantic v2** rigorosi con `ConfigDict(extra="forbid")` (`additionalProperties: false`), `allow_inf_nan=False` per rifiutare `NaN`/`Infinity`, tipi stretti (`StrictInt`, `StrictFloat`, evitando la trappola Python `isinstance(True, int) == True`) e approccio **reject, do not repair** (`400`).
    - Validatori `is_clean_text` (`len <= 1000` e `.isprintable()` per bloccare `\n`/`\r`/`\x00` contro log injection CWE-117).
    - Dependency FastAPI `Depends(require_auth(...))` per **autorizzazione decentralizzata** su tutti i microservizi interni (`auth`, `game-core`, `battle`, `log-service`), che verificano il Bearer JWT inoltrato dal Gateway e controllano `sub` / `roles` evitando il *confused deputy problem*.
- **Crittografia, Hashing & OAuth2**:
  - **Password Hashing**: `hashlib.scrypt` (`N=2**14, r=8, p=1`, salt 16 byte) + confronto in tempo costante `hmac.compare_digest` + `DUMMY_HASH` per prevenire user enumeration e timing attack, con limite massimo lunghezza password (128 caratteri).
  - **OAuth2 & JWT `RS256` (`PyJWT[crypto]`)**: login (`POST /api/auth/login` / `POST /api/auth/token`) su `auth` (unico container che monta `jwt_private.pem`), emissione token `RS256` con claims obbligatorie (`iss`, `aud`, `sub`, `iat`, `exp`, `jti`, `roles`). Verifica decentralizzata con `jwt_public.pem` e revoca al logout (**US-05**) tramite tabella SQLite indicizzata `revoked_tokens` in `auth` (esposta internamente via `POST /internal/auth/introspect`).
  - **Encryption at Rest (`common/encryption.py`)**: ciascuno dei 4 servizi stateful cifra i dati sensibili persistiti nel proprio database dedicato tramite `cryptography.fernet.Fernet` usando `/run/secrets/data_key` e gestendo `InvalidToken`.

### 3.3 Testing a 4 Livelli & Pipeline DevOps / Security Analysis (Lab 6, 7, 9)
- **Level 1 — Unit Tests (`pytest`)**: in `tests/` di ogni microservizio per funzioni pure senza rete né DB esterni (in `game-core`: `game_fsm`, calcolo danni/Carisma/abilità passive, starter `DX`/`SX`, reward RNG, team validator `0/4/5/6` carte e duplicati; in `auth`: `scrypt`, anti-timing, JWT `RS256`; in `battle`: orchestrazione sessione e aggregazione statistiche; in `api-gtw`: routing/Circuit Breaker; in `log-service`: parser e validazione log).
- **Level 2 — Component Tests Out-of-Process (`compose.<service>.yaml` + `service-stub/` + Bruno)**:
  - File dedicati `compose.auth.yaml`, `compose.game-core.yaml`, `compose.battle.yaml` e `compose.log.yaml` (`name: ase-<service>`, porte host dedicate es. `5001/5002`, `5003/5004`, `5006/5007`, `5008/5009`) che avviano in isolamento il microservizio target e `service-stub/` (che espone le rotte interne reali più `GET /__calls`, `POST /__reset`, `GET /health`, simulazione errori `500` -> `502` e ritardi `asyncio.sleep(5)` -> `504 upstream_timeout`).
  - Soddisfa ampiamente il requisito di component testing su **almeno 3 microservizi interni** escluso il Gateway (tutti e 4 i servizi interni `auth`, `game-core`, `battle`, `log-service` sono testabili con **Bruno v4** OpenCollection YAML).
- **Level 3 — Integration, Security & Access Tests (`Bruno` + `tests/test_service.py`)**:
  - Le stesse richieste Bruno vengono rieseguite sull'intero stack `compose.yaml` con `--env integration` puntando a `https://localhost:5005`, includendo le suite `security/` (`NaN`, `Infinity`, overflow, control char, payload oversize `413`, extra fields `400`) e `access/` (nessun token -> `401`, ruolo errato -> `403`, token scaduto/revocato o `alg: none` -> `401`).
- **Level 4 — Load Testing (`locustfile.py`)**: in root (e copiato in `docs/performance/`), simula utenti concorrenti sul core loop puntando esclusivamente ad `api-gtw` con `self.client.verify = "secrets/ca-bundle.pem"` (escluso dalla CI).
- **CI/CD (`.github/workflows/ci.yml`, `ci-frontend.yml`, `.github/dependabot.yml`)**:
  - **Job 1 (`tests`)**: `sh scripts/make-secrets.sh`, installazione `@usebruno/cli`, component test sui `compose.<service>.yaml` con `--cacert`, poi `docker compose up --build -d --wait`, seeding utenti/carte e integration/security/access test con Bruno (con `docker compose logs` su failure e `down` con `if: always()`).
  - **Job 2 (`security`)**: `bandit -r . -x ./tests --severity-level medium` (imponendo `verify=CA_BUNDLE` e `timeout` in `httpx`), `pip-audit -r` su ogni `requirements.txt`, e `trivy fs --scanners secret .` (con eventuale `trivy-secret.yaml` per i token fittizi nei test Bruno).
  - **Job 3 (`images`)**: matrix sui 5 microservizi + `postgres-logs` per eseguire `trivy image --severity CRITICAL,HIGH --ignore-unfixed` e `trivy config` su ogni `Dockerfile`.

### 3.4 Eliminazione degli Architectural Smells (Slide 8) & Security Smells (Slide 14)
| Smell di Riferimento (Slide 8 & 14) | Soluzione Adottata in *Mesa-Dictator* |
| :--- | :--- |
| **Multiple services in one container** (Slide 8) | I 5 microservizi backend (`api-gtw`, `auth`, `game-core`, `battle`, `log-service`) e `postgres-logs` girano ciascuno in un container isolato; `frontend/` gira in un container standalone esterno. |
| **No API Gateway / Publicly Accessible Microservices** (Slide 8 & 14) | Solo `api-gtw` espone la porta `5005` sull'host; i 4 microservizi interni e `postgres-logs` sono raggiungibili solo nella rete interna Docker Compose. |
| **Endpoint-based service interaction** (Slide 8) | Unica eccezione esplicitamente ammessa dalle specifiche d'esame (hostname statici Docker Compose). |
| **Wobbly service interaction** (Slide 8) | `https_client.py` (`httpx.AsyncClient`) impone **timeout espliciti** e **Circuit Breaker** sulle chiamate REST sincrone (`api-gtw -> *`, `battle -> game-core`, `auth -> game-core`, traducendo guasti/ritardi in `502`/`503`/`504`); i log verso `log-service` usano `BackgroundTasks` fire-and-forget non bloccante (`log_client.py`). |
| **Shared persistence** (Slide 8) | Pattern **Database-per-Service**: nessun `db-manager` e nessun DB condiviso; `auth.db`, `game_core.db`, `battle.db` (SQLite `WAL` su volumi separati) e `postgres-logs` (esclusivo di `log-service`). Tra domini si conservano solo ID logici (`user_id`, `card_id`), mai foreign key cross-DB. |
| **ESB misuse** (Slide 8) | Comunicazione diretta REST/JSON leggera su HTTPS senza broker o bus centralizzati pesanti. |
| **Insufficient Access Control / Multiple Auth / Centralized Auth** (Slide 14) | OAuth2 Password Flow + **JWT `RS256`** con `auth` unico emittente (`jwt_private.pem`) e **autorizzazione decentralizzata** (`Depends(require_auth)` con `jwt_public.pem`) su tutti i servizi interni. |
| **Unnecessary Privileges / Hardcoded Secrets / Non-Encrypted Data / Non-Secured Comms** (Slide 14) | `USER app` (`uid 10001`) nei 5 `Dockerfile` + `USER postgres` su PostgreSQL; **Docker Secrets** da `secrets/`; **Fernet** at-rest nei 4 servizi stateful + **`hashlib.scrypt`** per le password; **HTTPS/TLS** su tutte le tratte, incluso PostgreSQL (`ssl=on`). |

---

## 4. Struttura Visuale Proposta del Progetto Completo (Target Architecture)

La struttura seguente allinea l'architettura finale a **5 microservizi FastAPI + Gunicorn TLS** ([rotte-api.md](file:///home/mario/Github/Mesa-Dictator/documents/rotte-API/rotte-api.md)) con le specifiche ufficiali ([functional_requirements_updated.pdf](file:///home/mario/Github/Mesa-Dictator/documents/functional_requirements_updated.pdf), [Towards_the_Deadline_2026-27.pdf](file:///home/mario/Github/Mesa-Dictator/documents/Towards_the_Deadline_2026-27.pdf)) e con le convenzioni dei Lab 1–10 e delle Slide 1–14:

```text
Mesa-Dictator/
├── .github/
│   ├── dependabot.yml                       # Monitoraggio automatico dipendenze (pip, docker, github-actions - Lab 9)
│   └── workflows/
│       ├── ci.yml                           # Pipeline ASE: Job tests (Bruno component+integration), Job security (Bandit+pip-audit+Trivy fs), Job images (matrix Trivy)
│       └── ci-frontend.yml                  # Verifica standalone frontend: svelte-check, vite build, npm audit e Trivy image/config
│
├── .gitignore                               # Ignora .venv/, __pycache__/, .pytest_cache/, .env, secrets/, data/
├── INTERNAL_APIS.md                         # Documentazione contratti HTTP/HTTPS interni tra i 5 microservizi (convenzione Lab 6-10)
├── README.md                                # Quick-start guide: make-secrets.sh, compose up, avvio frontend standalone, esecuzione test
├── compose.yaml                             # Stack principale (5 microservizi + postgres-logs TLS) con Docker Secrets, x-health HTTPS e depends_on healthy
├── compose.auth.yaml                        # Component test isolato: auth + service-stub (name: ase-auth, porte 5001/5002)
├── compose.game-core.yaml                   # Component test isolato: game-core + service-stub (name: ase-game-core, porte 5003/5004)
├── compose.battle.yaml                      # Component test isolato: battle + service-stub (name: ase-battle, porte 5006/5007)
├── compose.log.yaml                         # Component test isolato: log-service + postgres-logs test (name: ase-log, porte 5008/5432)
├── locustfile.py                            # Level 4 Load Testing Locust contro api-gtw HTTPS (verify="secrets/ca-bundle.pem")
├── pytest.ini                               # Configurazione pytest ([pytest] testpaths = tests)
├── trivy-secret.yaml                        # Eccezioni controllate per Trivy secret scan su eventuali token fittizi nei test Bruno (Lab 10)
│
├── scripts/
│   ├── README.md                            # Documentazione uso scripts e generazione segreti
│   ├── make-secrets.sh                      # Genera cert/key X.509 per 7 componenti (SAN DNS:<svc>,localhost,127.0.0.1), ca-bundle.pem, RSA JWT, data_key, postgres_password
│   ├── seed-dev-data.sh                     # Script opzionale per seed utenti/carte in ambiente dev e CI prima dei test Bruno
│   └── seed_cards.py                        # Valida i dati delle 21 carte e genera/verifica catalog_seed.json ed encounters_seed.json
│
├── secrets/                                 # (Generata da make-secrets.sh, esclusa da git, montata via Docker Secrets in /run/secrets/*)
│   └── .gitkeep
│
├── cards/                                   # Asset grafici, bozze level-1..3 e dati seed delle 21 carte (20 dittatori + Gabibbo)
│   ├── catalog_seed.json                    # Dati strutturati delle 21 carte (20 dittatori + Gabibbo: id, name, faction DX/SX/Neutral, level 1..3, hp, attack, defense, charisma, passive)
│   ├── encounters_seed.json                 # Template scontri PvE (Easy/Medium/Hard, 5 carte avversarie, prob. fuga, pesi rarità reward)
│   ├── assets/                              # card-template.cct, frames/, symbols/
│   ├── img/                                 # I 21 ritratti JPEG (388x515) serviti da game-core
│   └── level-1..3/                          # Bozze JSON e PNG dei 20 dittatori regolari divisi per livello
│
├── common/                                  # Modulo condiviso copiato nei build context Docker dei servizi
│   ├── README.md                            # Documentazione moduli condivisi common/
│   ├── __init__.py
│   ├── secure.py                            # harden(app): middleware 413, Pydantic extra="forbid" + allow_inf_nan=False, exception_handler 400, Depends(require_auth)
│   ├── https_client.py                      # Client httpx.AsyncClient con verify=/run/secrets/ca, pooling, timeout espliciti e Circuit Breaker
│   ├── encryption.py                        # Helper cryptography.fernet.Fernet (/run/secrets/data_key) + gestione InvalidToken per DB at-rest
│   └── log_client.py                        # Invio asincrono non bloccante (BackgroundTasks) verso https://log-service:5005/internal/logs
│
├── api-gtw/                                 # [1] API GATEWAY (Stateless, unico container esposto su localhost:5005)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), CMD gunicorn main:app -k uvicorn.workers.UvicornWorker --certfile/keyfile
│   ├── requirements.txt                     # fastapi==..., gunicorn==..., uvicorn[standard]==..., httpx==..., PyJWT[crypto]==...
│   ├── openapi.yaml                         # Contratto OpenAPI 3.1.0 pubblico di tutte le rotte /api/*
│   ├── main.py                              # Entry-point FastAPI porta 5005: routing verso auth, game-core, battle, log-service; rate limiting; pass-through JWT
│   ├── rate_limiter.py                      # Rate limiting in-memory per IP / utente su gateway
│   └── tests/
│       └── test_gateway.py                  # Unit test FastAPI TestClient (routing, 401/403, circuit breaker, 413)
│
├── auth/                                    # [2] AUTH SERVICE (Register + Login/OAuth2 + Session/Profile — SQLite dedicato auth.db, NO Redis)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), monta jwt_private, jwt_public, data_key e volume /app/data
│   ├── requirements.txt                     # fastapi==..., gunicorn==..., uvicorn[standard]==..., SQLAlchemy==..., PyJWT[crypto]==..., cryptography==..., httpx==...
│   ├── openapi.yaml                         # OpenAPI 3.1.0
│   ├── main.py                              # /health, /api/auth/register*, /check-username, /login (/token), /logout, /refresh, /session, /profile*, /internal/auth/introspect
│   ├── schemas.py                           # Modelli Pydantic v2 strict (extra="forbid", max password 128 char, username sanitizzato)
│   ├── password_hasher.py                   # Hashing sicuro con hashlib.scrypt (N=2**14, r=8, p=1) + salt 16 byte + DUMMY_HASH + hmac.compare_digest
│   ├── jwt_manager.py                       # Emissione/verifica JWT RS256 (iss, aud, sub, iat, exp, jti, roles) + revoca su SQLite revoked_tokens
│   ├── models.py                            # Modelli SQLAlchemy su /app/data/auth.db (WAL mode): User, UserProfile, RevokedToken (campi sensibili cifrati Fernet)
│   └── tests/
│       └── test_auth.py                     # Level 1 Unit Test (scrypt, anti-timing, JWT RS256, revoca SQLite, registration starter orchestration)
│
├── game-core/                               # [3] GAME-CORE SERVICE (GameLogic/FSM + Catalogue/Collection + Teams — SQLite dedicato game_core.db)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), monta data_key, volume /app/data e asset cards/
│   ├── requirements.txt                     # fastapi==..., gunicorn==..., uvicorn[standard]==..., SQLAlchemy==..., PyJWT[crypto]==..., cryptography==..., httpx==...
│   ├── openapi.yaml                         # OpenAPI 3.1.0
│   ├── main.py                              # /health, /api/catalogue/*, /api/collection/*, /api/team*, /internal/collections/*, /internal/teams/*, /internal/fsm/*
│   ├── schemas.py                           # Modelli Pydantic v2 strict (extra="forbid", allow_inf_nan=False)
│   ├── game_fsm.py                          # Macchina a stati finiti pura (Setup->PlayerTurn->ResolveCombat->CheckWin->CheckReplacements->WaitReplacement->SwitchTurn->AssignReward->GameOver)
│   ├── combat_rules.py                      # Logica pura danni (Attacco, Difesa, bonus Carisma, 4 abilità passive Level 3), AI opponent e calcolo fuga
│   ├── starter_pack.py                      # Logica pura selezione 5 carte iniziali per fazione DX (Right) o SX (Left) (US-06, US-08)
│   ├── reward_rng.py                        # Logica pura estrazione pesata rarità (Level 1/2/3) in base a difficulty (US-12)
│   ├── team_validator.py                    # Logica pura validazione: esattamente 5 carte possedute senza duplicati (US-14..16)
│   ├── models.py                            # Modelli SQLAlchemy su /app/data/game_core.db (WAL): CardCatalogue, UserCollection, Team, TeamCard
│   ├── seeder.py                            # Popolamento idempotente all'avvio da cards/catalog_seed.json
│   └── tests/
│       ├── test_game_fsm.py                 # Level 1 Unit Test transizioni FSM complete (deploy 3+2, KO, WaitReplacement, win a 0 HP, abandon)
│       ├── test_combat_rules.py             # Level 1 Unit Test formula danni, Carisma, passive Lv3, AI opponent
│       └── test_collection_team.py          # Level 1 Unit Test starter DX/SX, reward RNG, boundary team (0, 4, 5, 6 carte, duplicati, non possedute)
│
├── battle/                                  # [4] BATTLE SERVICE (Encounter Session/Crash Recovery + History — SQLite dedicato battle.db)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), monta data_key e volume /app/data
│   ├── requirements.txt                     # fastapi==..., gunicorn==..., uvicorn[standard]==..., SQLAlchemy==..., PyJWT[crypto]==..., cryptography==..., httpx==...
│   ├── openapi.yaml                         # OpenAPI 3.1.0
│   ├── main.py                              # /health, /api/encounters/available*, /start, /active, /{id}/state|attack|swap|choose-card|escape|result, /api/history/*
│   ├── schemas.py                           # Modelli Pydantic v2 strict (extra="forbid", allow_inf_nan=False)
│   ├── encounter_orchestrator.py            # Coordina avvio/mosse/chiusura invocando game-core (/internal/teams/*/validate-for-battle, /internal/fsm/*, /reward)
│   ├── state_recovery.py                    # Salvataggio/ripristino atomico su battle.db ad ogni turno per crash recovery (US-25)
│   ├── history_stats.py                     # Registrazione immutabile match conclusi e aggregazione statistiche utente/match (US-23, US-24)
│   ├── models.py                            # Modelli SQLAlchemy su /app/data/battle.db (WAL): EncounterTemplate, ActiveEncounter, EncounterHistory (Fernet at-rest)
│   ├── seeder.py                            # Popolamento idempotente all'avvio da cards/encounters_seed.json
│   └── tests/
│       └── test_battle.py                   # Level 1 Unit Test (crash recovery su tmp_path, orchestrazione esito/history, statistiche match)
│
├── log-service/                             # [5] LOG SERVICE (Centralized Audit & Event Logging — PostgreSQL dedicato postgres-logs)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), monta postgres_password, data_key e cert/ca
│   ├── requirements.txt                     # fastapi==..., gunicorn==..., uvicorn[standard]==..., SQLAlchemy==..., psycopg[binary]==..., cryptography==..., PyJWT[crypto]==...
│   ├── openapi.yaml                         # OpenAPI 3.1.0
│   ├── main.py                              # /health, POST /internal/logs (ingestione eventi), GET /internal/logs, GET /api/logs (query filtrata)
│   ├── schemas.py                           # Modelli Pydantic v2 LogEvent (service, level, event_type, user_id, trace_id, payload)
│   ├── log_ingestor.py                      # Validazione, sanitizzazione CWE-117 e cifratura at-rest Fernet dei campi sensibili
│   ├── models.py                            # Modelli SQLAlchemy verso PostgreSQL 16 TLS (sslmode=verify-full, tabella audit_logs indicizzata)
│   └── tests/
│       └── test_log_service.py              # Level 1 Unit Test (validazione payload log, anti-log-injection, cifratura campi)
│
├── service-stub/                            # Test Double (Stub + Spy) FastAPI per component test isolati (compose.<service>.yaml - Lab 6)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), HTTPS /run/secrets/cert|key
│   ├── requirements.txt                     # fastapi==..., gunicorn==..., uvicorn[standard]==...
│   └── main.py                              # Simula dipendenze (game-core, auth, log-service), espone /__calls, /__reset, /health, error 500 e sleep 5s
│
├── tests/                                   # Suite di Component, Integration, Security e Access Test (Level 2 & 3 - Lab 6, 8, 10)
│   ├── test_service.py                      # Integration tests end-to-end con pytest + httpx (verify=secrets/ca-bundle.pem)
│   └── bruno/                               # Collezione Bruno v4 (OpenCollection YAML)
│       ├── .gitignore
│       ├── opencollection.yml               # opencollection: 1.0.0
│       ├── environments/
│       │   ├── auth-component.yml           # authUrl=https://localhost:5001, stubUrl=https://localhost:5002
│       │   ├── game-core-component.yml      # gameCoreUrl=https://localhost:5003, stubUrl=https://localhost:5004
│       │   ├── battle-component.yml         # battleUrl=https://localhost:5006, stubUrl=https://localhost:5007
│       │   ├── log-component.yml            # logUrl=https://localhost:5008
│       │   └── integration.yml              # Tutti gli URL puntano ad api-gtw (https://localhost:5005)
│       ├── auth/                            # Test registrazione, login RS256, profilo, logout/revoca SQLite (2xx / 4xx)
│       ├── auth-stub/                       # Test interazione auth <-> stub (/ __reset, /__calls, 502, 504)
│       ├── game-core/                       # Test catalogo, collezione, starter DX/SX, team != 5 carte, step FSM (2xx / 4xx)
│       ├── game-core-stub/                  # Test interazione game-core <-> log-service stub
│       ├── battle/                          # Test start 3+2, attack, swap, choose-card, escape, win, crash recovery, history (2xx / 4xx)
│       ├── battle-stub/                     # Test interazione battle <-> game-core stub (502, timeout 504, reward)
│       ├── log-service/                     # Test ingestione audit log e query filtrata (2xx / 4xx)
│       ├── security/                        # Test input ostili: NaN, Infinity, extra fields, payload >10KB (413), control chars (400)
│       └── access/                          # Test JWT: no token (401), ruolo errato (403), token scaduto/revocato (401), alg: none (401)
│
├── frontend/                                # Container standalone (ESTERNO a compose.yaml del backend, US-28)
│   ├── .dockerignore
│   ├── Dockerfile                           # Build multi-stage Node + utente non-root, parla solo con https://localhost:5005
│   ├── .npmrc
│   ├── package.json                         # @sveltejs/kit ^3.0.0, svelte ^5.57.1, vite ^8.3.0, typescript ^6.0.3
│   ├── tsconfig.json
│   ├── vite.config.ts
│   ├── static/
│   │   ├── robots.txt
│   │   ├── frames/                          # Cornici SVG leggere per il rendering dinamico delle carte
│   │   └── symbols/                         # Simboli SVG (Level 1..3 DX/SX)
│   └── src/
│       ├── app.d.ts
│       ├── app.html
│       ├── lib/
│       │   ├── index.ts
│       │   ├── api/                         # Client HTTP verso https://localhost:5005/api/*
│       │   │   ├── client.ts                # Fetch wrapper con Bearer JWT, refresh token e redirect su 401 (US-05)
│       │   │   ├── auth.api.ts
│       │   │   ├── catalogue.api.ts
│       │   │   ├── collection.api.ts
│       │   │   ├── team.api.ts
│       │   │   ├── encounters.api.ts
│       │   │   └── history.api.ts
│       │   ├── state/                       # Stato reattivo globale con Svelte 5 Runes (.svelte.ts)
│       │   │   ├── auth.svelte.ts           # Utente loggato, JWT token, stato fazione scelta
│       │   │   ├── team.svelte.ts           # Stato del team (5 slot) ed esito validazione
│       │   │   └── battle.svelte.ts         # Stato dell'encounter attivo (3 campo + 2 riserva vs 5 avversari)
│       │   ├── types/
│       │   │   └── game.ts                  # Interfacce TypeScript: Card, Faction ('DX'|'SX'), Team, EncounterState, MatchHistory
│       │   └── components/
│       │       ├── Navbar.svelte            # Navigazione principale + profilo/avatar e Logout
│       │       ├── DictatorCard.svelte      # Componente carta (sovrappone cornice SVG Level 1/2/3, ritratto, stats e abilità)
│       │       ├── CardDetailModal.svelte   # Modale dettaglio completo carta (US-11)
│       │       ├── TeamSlotGrid.svelte      # Griglia a 5 slot con banner di validazione (US-14, US-15, US-16)
│       │       ├── BattleField.svelte       # Arena 3 carte in campo + 2 in panchina contro il team avversario (US-18..22)
│       │       └── BattleResultModal.svelte # Schermata esito (win/loss/escaped) e carta premio vinta (US-12, US-20)
│       └── routes/
│           ├── +layout.svelte               # Layout globale, controllo sessione attiva e banner "Riprendi scontro in corso" (US-03, US-25)
│           ├── +page.svelte                 # Dashboard principale / Home
│           ├── login/+page.svelte           # Form di Login (US-02)
│           ├── register/+page.svelte        # Registrazione + scelta fazione iniziale Right (DX) / Left (SX) (US-01, US-06, US-08)
│           ├── profile/+page.svelte         # Modifica nome e upload Avatar (US-04)
│           ├── catalogue/+page.svelte       # Esplorazione catalogo completo delle 21 carte (US-10, US-11)
│           ├── collection/+page.svelte      # Carte possedute dal giocatore (US-09)
│           ├── team/+page.svelte            # Creazione, modifica e validazione del Team da 5 carte (US-14, US-15, US-16)
│           ├── encounters/
│           │   ├── +page.svelte             # Lista scontri disponibili (difficoltà, team nemico, reward, prob. fuga - US-17)
│           │   └── [id]/+page.svelte        # Selezione 3 carte da schierare + Arena di combattimento a turni (US-18..22, US-25)
│           └── history/
│               ├── +page.svelte             # Lista scontri passati con data ed esito (US-23)
│               └── [id]/+page.svelte        # Statistiche dettagliate del singolo match (US-24)
│
├── documents/                               # Documentazione interna di progettazione, analisi e bozze storiche (già presente)
│   ├── Progetto-ase-gruppo-MESA.pdf
│   ├── Towards_the_Deadline_2026-27.pdf
│   ├── acceptance-criteria.pdf
│   ├── functional_requirements_updated.pdf
│   ├── project-backlog.pdf
│   ├── project-kickoff-updated.pdf
│   ├── struttura-progetto.md
│   ├── struttura-progetto.pdf
│   ├── altro/
│   ├── architetture/
│   ├── game_core_state_machine/
│   └── rotte-API/
│
└── docs/                                    # Deliverable ufficiali richiesti per la consegna finale dal regolamento ASE
    ├── openapi/                             # Copie delle specifiche openapi.yaml di api-gtw e dei 4 microservizi interni
    ├── api-tests/                           # Export JSON (Bruno/Postman compatible) delle collezioni Bruno (component + integration per i 4 servizi interni)
    ├── performance/
    │   └── locustfile.py                    # Copia test di carico Locust indirizzato esclusivamente ad api-gtw
    ├── ci/
    │   ├── ci.yml                           # Copia dei workflow GitHub Actions (richiesta esplicitamente nelle specifiche)
    │   └── ci-frontend.yml
    └── report/
        ├── Monster_Tamers_Backlog_Final.xlsx # Backlog completato con AC e Depends on ("none" per US-01, rimosso ref. US-13 da US-28)
        └── Final_Report.pdf                 # Report finale in inglese: Architettura/Smells, User Stories, Game Rules & Flow, Testing/Locust, Security Data/Auth/Analyses con Docker Scout, STRIDE Threat Model, Use of Generative AI, Additional Features
```

---

### Note Chiave sulle Scelte Strutturali
1. **Taglio Finale a 5 Microservizi & Database-per-Service**: accorpare i microservizi intorno ai confini naturali del dominio (`api-gtw`, `auth`, `game-core`, `battle`, `log-service`) elimina la duplicazione operativa di 8 servizi e le catene di chiamate fragili verso un `db-manager` centrale (single point of failure). Ogni servizio stateful è proprietario esclusivo del proprio database (**3 SQLite `WAL`** dedicati per `auth`, `game-core` e `battle`; **1 PostgreSQL 16 TLS** dedicato per `log-service`), azzerando lo smell *Shared persistence* (Slide 8) senza introdurre hop di rete extra sulla persistenza.
2. **Separazione `game-core` (`game_fsm`) vs `battle` (`encounter` + `history`)**: `game-core` custodisce il dominio puro delle carte, della collezione, della validazione team e dell'intero motore delle regole di combattimento (`game_fsm.py` + `combat_rules.py`), facilmente verificabile con Level 1 unit test. `battle` orchestra la sessione attiva persistendone lo stato su `battle.db` a ogni turno per il crash recovery (**US-25**) e scrive atomicamente nello stesso database il registro immutabile dello storico e delle statistiche (**US-23, US-24**).
3. **Logging Centralizzato Non Bloccante (`log-service` + PostgreSQL)**: tutti gli eventi di audit, sicurezza ed errori vengono spediti dai 4 microservizi via FastAPI `BackgroundTasks` verso `POST /internal/logs`. Un eventuale rallentamento di `log-service` o `postgres-logs` non propaga errori né latenza sul core loop di gioco.
4. **Conformità ASE (`docs/` e Component Testing)**: escludendo `api-gtw`, restano **4 microservizi interni** (`auth`, `game-core`, `battle`, `log-service`), superando la soglia minima di 3 microservizi interni richiesta da [functional_requirements_updated.pdf](file:///home/mario/Github/Mesa-Dictator/documents/functional_requirements_updated.pdf) per i test Bruno e le specifiche OpenAPI in `docs/`.
5. **Rendering Carte e Isolamento del Frontend**: i dati strutturati delle 21 carte (20 dittatori regolari + Gabibbo finale) alimentano `game-core` via `cards/catalog_seed.json`, mentre `DictatorCard.svelte` compone dinamicamente i ritratti `cards/img/*.jpeg` con le cornici SVG, i simboli `DX`/`SX` e i valori delle statistiche. Il `Dockerfile` in `frontend/` resta indipendente dal `compose.yaml` di root e dialoga esclusivamente con `api-gtw` su `https://localhost:5005`.

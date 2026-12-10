# Monster Tamers — Gruppo MESA

[![Course](https://img.shields.io/badge/ASE-2026%2F2027-blue.svg)](./docs_blob/functional_requirements_updated.pdf)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB.svg?logo=python&logoColor=white)](./requirements-common.txt)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.165.1-009688.svg?logo=fastapi&logoColor=white)](./requirements-common.txt)
[![SvelteKit](https://img.shields.io/badge/SvelteKit-5-FF3E00.svg?logo=svelte&logoColor=white)](./src/frontend/package.json)
[![Security](https://img.shields.io/badge/TLS%20%2B%20RS256-Zero%20Trust-success.svg)](./GUIDELINE.md)

Progetto universitario di **Advanced Software Engineering (2026/2027)** realizzato dal **Gruppo MESA**: un gioco di carte collezionabili online basato su un'architettura a **microservizi sicuri, containerizzati e privi di architectural smells**, con un **frontend standalone** in SvelteKit 5.

---

## Il Team

| Membro                 | Ruolo Principale         | Componenti Assegnati                                        |
| :--------------------- | :----------------------- | :---------------------------------------------------------- |
| **Enrico Fiasco**      | Game Logic & Frontend    | `cards_team`, `duels`, `frontend` (coordinamento & docs)    |
| **Simone Infantino**   | Identity & Auth          | `registration`, `login` (Bloom Filter, Argon2id, JWT RS256) |
| **Antonio Tamborrino** | Edge & Integration              | `gateway` (HTTPS, JWT/Revocation, Rate Limit), Locust & E2E                                    |
| **Mario Stabile**      | Infra, Observability & Security | `logger` (Pull Scheduler + MongoDB), Infrastruttura, Segreti (`secrets/`), `compose.yaml`, Security Analysis & CI |

---

## Il Gioco: Monster Tamers

**Monster Tamers** è un gioco di carte tattico a turni **3 vs 3 in campo + 2 in riserva**, giocato contro una campagna lineare progressiva fino allo scontro finale contro il Boss.

### Carte, Fazioni & Regole Principali

- **Catalogo Ufficiale ([`cards/catalog.json`](./cards/catalog.json))**:
  - **20 carte collezionabili** divise in **3 livelli** di rarità e potenza (`10` di Livello 1, `6` di Livello 2, `4` di Livello 3), bilanciate `10 DX` e `10 SX`.
  - **1 Carta Boss Finale** non ottenibile (`gabibbo` — **Gabibbo Supremo**), con statistiche **~2.5×** rispetto alle carte di Livello 3 e abilità passiva dedicata.
  - Ogni carta possiede **Vita (`HP`)**, **Attacco (`ATK`)**, **Difesa (`DEF`)**, **Carisma (`%`)** (che potenzia tutte le statistiche delle carte alleate vive sul tavolo) e, per il Livello 3 e il Boss, un'**abilità passiva unica**.
- **Onboarding & Fazione (`DX` vs `SX`)**:
  - Alla prima inizializzazione, il giocatore sceglie la propria fazione (**`DX`** `+5% ATK` oppure **`SX`** `+5% DEF`) e riceve **5 carte casuali di Livello 1**.
  - **Faction Bonus di Tavolo**: il bonus fazione si attiva **solo** quando **tutte le carte vive schierate sul tavolo appartengono allo stesso orientamento** (`DX` o `SX`). Un tavolo misto annulla il bonus fazione (`+0%`).
- **Team & Campagna Lineare (`stage_1` → `stage_8` Boss)**:
  - Il giocatore prepara un team valido di esattamente **5 carte possedute distinte**.
  - Affronta **8 stage a difficoltà scalare** (`easy` → `medium` → `hard` → `boss`). Sconfiggere uno stage sblocca il successivo; tutti gli stage già sbloccati sono **liberamente ripetibili** per ottenere nuove carte reward (`US-12`) con drop rate crescente verso le carte rare.
  - **Boss Finale (`stage_8`)**: squadra composta dal **Gabibbo Supremo** affiancato da **tutte e 4 le carte di Livello 3**.
- **Combattimento, Fuga & Persistenza Crash-Safe**:
  - Ad ogni turno il giocatore sceglie un'azione tra **`ATTACK`**, **`SWAP_CARD`** (cambio con la panchina) ed **`ESCAPE`** (fuga **assicurata al 100%**, senza tiro probabilistico, che termina l'incontro senza reward).
  - La UI viene aggiornata esclusivamente tramite pacchetti JSON **`DuelStateSnapshot`** emessi dal backend (nessuna business logic lato client).
  - Ogni transizione della **macchina a stati (FSM)** viene salvata atomicamente in forma cifrata su **Redis AOF** e con checkpoint su **SQLite**, permettendo al giocatore di riprendere esattamente dall'ultimo stato in caso di disconnessione o crash del server (`US-25`).

```mermaid
stateDiagram-v2
    [*] --> Setup
    Setup --> PlayerTurn : "INIT_DONE"
    PlayerTurn --> PlayerTurn : "SWAP_CARD"
    PlayerTurn --> ResolveCombat : "ATTACK"
    PlayerTurn --> FinalizeEscape : "ESCAPE (100%)"
    ResolveCombat --> AssignReward : "Nemico 0 HP (Win)"
    ResolveCombat --> GameOver : "Player 0 HP (Loss)"
    ResolveCombat --> WaitReplacement : "Slot KO & Riserva viva"
    ResolveCombat --> PlayerTurn : "Prossimo turno"
    WaitReplacement --> PlayerTurn : "CHOOSE_CARD"
    WaitReplacement --> FinalizeEscape : "ESCAPE (100%)"
    AssignReward --> UnlockNextStage : "REWARD_GRANTED"
    UnlockNextStage --> GameOver
    FinalizeEscape --> GameOver
    GameOver --> [*]
```

---

## Architettura a Microservizi

L'architettura adotta un **API Gateway** davanti a **5 microservizi interni indipendenti**, ciascuno con il proprio **datastore isolato** (zero _Shared Database_ smell) e comunicazioni organizzate in un **grafo aciclico diretto (DAG)** sopra **HTTPS TLS self-signed**.

```mermaid
flowchart LR
    FE["Frontend Standalone<br/>(SvelteKit 5 · :4173)"] -- "HTTPS :8443" --> GW["API Gateway<br/>(:8443 · Stateless)"]

    GW --> REG["Registration<br/>(:8001)"]
    GW --> LOG["Login<br/>(:8002)"]
    GW --> CT["Cards & Team<br/>(:8003)"]
    GW --> DU["Duels<br/>(:8004)"]

    LOG -- "Bloom Filter + Verify" --> REG
    DU -- "Battle Context + Rewards" --> CT

    REG --- RDB[("SQLite + Redis")]
    LOG --- LRD[("Redis Sessions")]
    CT --- CDB[("SQLite + Avatars")]
    DU --- DDB[("Redis AOF + SQLite")]

    LGR["Logger<br/>(:8005 · Pull ogni 5s)"] -- "GET /internal/logs" --> GW
    LGR -- "GET /internal/logs" --> REG
    LGR -- "GET /internal/logs" --> LOG
    LGR -- "GET /internal/logs" --> CT
    LGR -- "GET /internal/logs" --> DU
    LGR --- MDB[("MongoDB")]
```

### Panoramica dei Servizi

| Servizio         | Porta  | Datastore Dedicato | Responsabilità                                                                                                   | Specifiche                                                                                             |
| :--------------- | :----- | :----------------- | :--------------------------------------------------------------------------------------------------------------- | :----------------------------------------------------------------------------------------------------- |
| **API Gateway**  | `8443` | Nessuno            | Entry point HTTPS pubblico, verifica JWT `RS256` + revoca sessione, rate limiting, CORS, routing                 | [`gateway.yaml`](./docs/openapi/gateway.yaml) · [`TODO`](./src/backend/gateway/TODO.md)                |
| **Registration** | `8001` | SQLite + Redis     | Registrazione (`Argon2id + pepper`), _envelope encryption_ `user_dek` da password, Bloom Filter username         | [`registration.yaml`](./docs/openapi/registration.yaml) · [`TODO`](./src/backend/registration/TODO.md) |
| **Login**        | `8002` | Redis              | OAuth2 Password Grant (`POST /token`), cache Bloom Filter, emissione JWT `RS256`, revoca `jti` (`logout`), JWKS  | [`login.yaml`](./docs/openapi/login.yaml) · [`TODO`](./src/backend/login/TODO.md)                      |
| **Cards & Team** | `8003` | SQLite + FS        | Catalogo 20 carte + Boss, fazione & starter, avatar (magic bytes), collezione, validazione team da 5 carte       | [`cards_team.yaml`](./docs/openapi/cards_team.yaml) · [`TODO`](./src/backend/cards_team/TODO.md)       |
| **Duels**        | `8004` | Redis AOF + SQLite | Campagna lineare + Boss Gabibbo, FSM duelli, faction bonus di tavolo, snapshot JSON UI, storico & crash recovery | [`duels.yaml`](./docs/openapi/duels.yaml) · [`TODO`](./src/backend/duels/TODO.md)                      |
| **Logger**       | `8005` | MongoDB            | Polling periodico (`GET /internal/logs`) dai servizi, sanitizzazione segreti, audit query                        | [`logger.yaml`](./docs/openapi/logger.yaml) · [`TODO`](./src/backend/logger/TODO.md)                   |
| **Frontend**     | `4173` | Nessuno            | Container Docker standalone **fuori** dalla rete Compose backend; parla solo con `https://localhost:8443`        | [`src/frontend`](./src/frontend) · [`TODO`](./src/frontend/TODO.md)                                    |

---

## Sicurezza & Convenzioni di Progetto

- **Stack Tecnologico Bloccato**: tutti i microservizi condividono le versioni esatte (`==`) definite in [`requirements-common.txt`](./requirements-common.txt) (`Python 3.12`, `fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `PyJWT[crypto]==2.15.1`, `argon2-cffi==25.1.0`, `cryptography==51.0.0`, `httpx==0.29.0`, `aiosqlite==0.22.1`, `redis==8.2.0`, `motor==3.7.1`, `pymongo==4.20.2`).
- **Database Cifrati per Utente**:
  - `registration.db`: password hashate con `Argon2id + pepper`; `user_dek` AES-256-GCM cifrata tramite KEK derivata dalla password dell'utente (`PBKDF2-HMAC-SHA256` + `kdf_salt`) per proteggere i dati sensibili a riposo.
  - `cards_team.db`, `duels.db` e stati attivi in `duels-redis`: cifratura at-rest `AES-256-GCM` con chiave derivata per utente (`HKDF-SHA256`).
- **Zero Trust & Trasporto Sicuro**:
  - Tutti i container girano come utente non-root (`USER appuser`) ed espongono solo **HTTPS** con certificati firmati dalla CA interna.
  - Identità estratta solo da `claims["sub"]` del JWT `RS256` verificato; endpoint `/internal/*` protetti da `X-Internal-Service-Token`.
  - Pattern matching strutturale obbligatorio (`match ... case`) per elaborare dizionari e payload JSON (vedi [`GUIDELINE.md`](./GUIDELINE.md)).

---

## Struttura del Repository

```text
.
├── cards/                      # Catalogo JSON, immagini carte (incluso Boss Gabibbo) e template grafici
├── docs/
│   ├── api-contracts.md        # Specifiche complete REST, regole gioco, FSM e testing
│   ├── openapi/                # Specifiche OpenAPI 3.1 per Gateway e 5 microservizi
│   ├── bruno/                  # Export JSON delle collezioni Bruno (component + integration)
│   ├── locust/                 # Copia deliverable di locustfile.py
│   └── ci/                     # Copia workflow GitHub Actions
├── docs_blob/                  # Requisiti ufficiali del corso e macchina a stati (game_fsm.txt)
├── src/
│   ├── backend/                # gateway, registration, login, cards_team, duels, logger (app/ + tests/{unit,component}/)
│   └── frontend/               # Applicazione standalone SvelteKit 5 + TypeScript (con TODO.md)
├── scripts/                    # generate_secrets.* e runner unificato run_tests.sh
├── tests/
│   ├── integration/            # Integration tests end-to-end Bruno (contro Gateway :8443)
│   └── system/                 # System tests (segreti/TLS + Locust performance suite)
├── .githooks/                  # Git pre-commit hook (ruff check + ruff format --check)
├── .github/workflows/ci.yml    # Pipeline CI a job separati: unit-tests -> security-checks + frontend-check
├── GUIDELINE.md                # Manuale tecnico uniforme per gli sviluppatori
├── GEMINI.md                   # Istruzioni operative per assistenti AI
├── TODO.md                     # Checklist generale del progetto fino alla consegna
└── requirements-common.txt     # Versioni Python 3.12 comuni bloccate
```

---

## Get Started & Testing

> [!NOTE]
> Il repository è attualmente nella fase di implementazione attiva dei servizi a partire dall'architettura, dai contratti OpenAPI e dalle checklist [`TODO.md`](./TODO.md). I comandi di avvio `docker compose up` e generazione segreti saranno operativi al completamento della card Sprint 1 dedicata.

### Prerequisiti

- **Docker** & **Docker Compose v2**
- **uv** (gestore ambienti/comandi Python 3.12)
- **Node.js 22+** (per sviluppo/check locale del frontend standalone)
- **Bruno** (per eseguire le collezioni component e integration)

### Comandi già eseguibili sul repository

```bash
# Check TypeScript & SvelteKit del frontend standalone
cd src/frontend && npm install && npm run check

# Pipeline completa (Stage 1: Ruff + Unit/System -> Stage 2: Bandit + pip-audit)
./scripts/run_tests.sh pipeline

# Oppure per singolo servizio/componente
./scripts/run_tests.sh unit duels
./scripts/run_tests.sh component cards_team

# Performance test Locust (a backend avviato su https://localhost:8443)
uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443
```

### Flusso di Avvio Previsto (Backend + Frontend Standalone)

1. **Generazione segreti e certificati TLS self-signed** in `./secrets/` (CA, cert servizi, chiavi `RS256`, token interni e master keys).
2. **Avvio dell'intero backend**:
   ```bash
   docker compose up --build
   ```
3. **Avvio del frontend standalone** (container separato fuori dalla rete Compose backend, collegato a `https://localhost:8443`):
   ```bash
   docker build -t mesa-frontend ./src/frontend
   docker run --rm -p 4173:4173 mesa-frontend
   ```
4. **Verifica suite Bruno**:
   - Component tests isolati per i 5 servizi interni: `src/backend/<service>/tests/component/` (`./scripts/run_tests.sh component all`)
   - Integration tests end-to-end attraverso il Gateway: [`tests/integration/`](./tests/integration) (`./scripts/run_tests.sh integration`)

---

## Documentazione & Link Utili

- **Specifiche API & Regole di Gioco**: [`docs/api-contracts.md`](./docs/api-contracts.md)
- **Linee Guida Sviluppo**: [`GUIDELINE.md`](./GUIDELINE.md)
- **Roadmap & Checklist Consegna**: [`TODO.md`](./TODO.md)
- **Board SCRUM Trello (attiva)**: [MESA Project](https://trello.com/b/VbdTdiHX/mesa-project)

### Link del Progetto (condivisi dal gruppo)

- [File condiviso progetto](https://docs.google.com/presentation/d/15-7VSCgXI962JG6k2QvxUnGT-yVEYgQN0yV3CuSWJ5k/edit?usp=sharing)
- [File condiviso user stories/acceptance criteria/dependencies](https://docs.google.com/spreadsheets/d/10jLkWbTuTwDqLbmPGDEJy9hcYPic4o-HmIHgzYkTbps/edit?gid=1880381308#gid=1880381308)
- [Sito carte](https://cardconjurer.com/)
- [Trello](https://trello.com/b/VbdTdiHX/mesa-project)

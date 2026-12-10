# Monster Tamers — MESA Group

[![Course](https://img.shields.io/badge/ASE-2026%2F2027-blue.svg)](./docs_blob/functional_requirements_updated.pdf)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB.svg?logo=python&logoColor=white)](./requirements-common.txt)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.165.1-009688.svg?logo=fastapi&logoColor=white)](./requirements-common.txt)
[![SvelteKit](https://img.shields.io/badge/SvelteKit-5-FF3E00.svg?logo=svelte&logoColor=white)](./src/frontend/package.json)
[![Security](https://img.shields.io/badge/TLS%20%2B%20RS256-Zero%20Trust-success.svg)](./GUIDELINE.md)

University project for **Advanced Software Engineering (2026/2027)** by **MESA Group**: an online collectible card game built on a **secure, containerized microservices architecture free of architectural smells**, with a **standalone SvelteKit 5 frontend**.

---

## The Team

| Member                 | Primary Role                   | Assigned Components                                                                                             |
| :--------------------- | :----------------------------- | :-------------------------------------------------------------------------------------------------------------- |
| **Enrico Fiasco**      | Game Logic & Frontend          | `cards_team`, `duels`, `frontend` (coordination & docs)                                                         |
| **Simone Infantino**   | Identity & Auth                | `registration`, `login` (Bloom Filter, Argon2id, JWT RS256)                                                     |
| **Antonio Tamborrino** | Edge & Integration             | `gateway` (HTTPS, JWT/Revocation, Rate Limit), Locust & E2E                                                     |
| **Mario Stabile**      | Infra, Observability & Security | `logger` (Pull Scheduler + MongoDB), Infrastructure, Secrets (`secrets/`), `compose.yaml`, Security Analysis & CI |

---

## The Game: Monster Tamers

**Monster Tamers** is a turn-based tactical card game (**3 vs 3 on the field + 2 on the bench**), played through a linear progressive campaign up to the final Boss encounter.

### Cards, Factions & Core Rules

- **Official Catalog ([`cards/catalog.json`](./cards/catalog.json))**:
  - **20 collectible cards** across **3 rarity and power tiers** (`10` Level 1, `6` Level 2, `4` Level 3), balanced `10 DX` and `10 SX`.
  - **1 unobtainable Final Boss card** (`gabibbo` — **Gabibbo Supremo**), with stats **~2.5×** higher than Level 3 cards and a dedicated passive ability.
  - Each card has **Health (`HP`)**, **Attack (`ATK`)**, **Defense (`DEF`)**, **Charisma (`%`)** (which boosts all stats of allied cards alive on the field), and, for Level 3 and the Boss, a **unique passive ability**.
- **Onboarding & Faction (`DX` vs `SX`)**:
  - Upon first initialization, the player chooses a faction (**`DX`** `+5% ATK` or **`SX`** `+5% DEF`) and receives **5 random Level 1 cards**.
  - **Board Faction Bonus**: the faction bonus activates **only** when **all live cards deployed on the field share the same alignment** (`DX` or `SX`). A mixed field cancels the faction bonus (`+0%`).
- **Team & Linear Campaign (`stage_1` → `stage_8` Boss)**:
  - The player builds a valid team of exactly **5 distinct owned cards**.
  - Battles through **8 scaling-difficulty stages** (`easy` → `medium` → `hard` → `boss`). Defeating a stage unlocks the next one; all unlocked stages are **freely repeatable** to earn new reward cards (`US-12`) with increasing drop rates toward rare cards.
  - **Final Boss (`stage_8`)**: team composed of **Gabibbo Supremo** flanked by **all 4 Level 3 cards**.
- **Combat, Escape & Crash-Safe Persistence**:
  - On each turn, the player chooses an action among **`ATTACK`**, **`SWAP_CARD`** (bench swap), and **`ESCAPE`** (**100% guaranteed escape**, no probability roll, ending the encounter without rewards).
  - The UI is updated exclusively via **`DuelStateSnapshot`** JSON payloads emitted by the backend (no client-side business logic).
  - Every **state machine (FSM)** transition is atomically saved in encrypted form to **Redis AOF** and checkpointed to **SQLite**, allowing the player to resume from the exact last state after a disconnect or server crash (`US-25`).

```mermaid
stateDiagram-v2
    [*] --> Setup
    Setup --> PlayerTurn : "INIT_DONE"
    PlayerTurn --> PlayerTurn : "SWAP_CARD"
    PlayerTurn --> ResolveCombat : "ATTACK"
    PlayerTurn --> FinalizeEscape : "ESCAPE (100%)"
    ResolveCombat --> AssignReward : "Enemy 0 HP (Win)"
    ResolveCombat --> GameOver : "Player 0 HP (Loss)"
    ResolveCombat --> WaitReplacement : "KO Slot & Live Bench"
    ResolveCombat --> PlayerTurn : "Next turn"
    WaitReplacement --> PlayerTurn : "CHOOSE_CARD"
    WaitReplacement --> FinalizeEscape : "ESCAPE (100%)"
    AssignReward --> UnlockNextStage : "REWARD_GRANTED"
    UnlockNextStage --> GameOver
    FinalizeEscape --> GameOver
    GameOver --> [*]
```

---

## Microservices Architecture

The architecture places an **API Gateway** in front of **5 independent internal microservices**, each with its own **isolated datastore** (zero _Shared Database_ smell) and communication organized as a **directed acyclic graph (DAG)** over **self-signed TLS HTTPS**.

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

    LGR["Logger<br/>(:8005 · Pull every 5s)"] -- "GET /internal/logs" --> GW
    LGR -- "GET /internal/logs" --> REG
    LGR -- "GET /internal/logs" --> LOG
    LGR -- "GET /internal/logs" --> CT
    LGR -- "GET /internal/logs" --> DU
    LGR --- MDB[("MongoDB")]
```

### Services Overview

| Service          | Port   | Dedicated Datastore | Responsibilities                                                                                                 | Specifications                                                                                         |
| :--------------- | :----- | :------------------ | :--------------------------------------------------------------------------------------------------------------- | :----------------------------------------------------------------------------------------------------- |
| **API Gateway**  | `8443` | None                | Public HTTPS entry point, `RS256` JWT verification + session revocation, rate limiting, CORS, routing            | [`gateway.yaml`](./docs/openapi/gateway.yaml) · [`TODO`](./src/backend/gateway/TODO.md)                |
| **Registration** | `8001` | SQLite + Redis      | Registration (`Argon2id + pepper`), password-derived `user_dek` envelope encryption, username Bloom Filter       | [`registration.yaml`](./docs/openapi/registration.yaml) · [`TODO`](./src/backend/registration/TODO.md) |
| **Login**        | `8002` | Redis               | OAuth2 Password Grant (`POST /token`), Bloom Filter cache, `RS256` JWT issuance, `jti` revocation (`logout`), JWKS | [`login.yaml`](./docs/openapi/login.yaml) · [`TODO`](./src/backend/login/TODO.md)                      |
| **Cards & Team** | `8003` | SQLite + FS         | 20-card catalog + Boss, faction & starters, avatar (magic bytes), collection, 5-card team validation             | [`cards_team.yaml`](./docs/openapi/cards_team.yaml) · [`TODO`](./src/backend/cards_team/TODO.md)       |
| **Duels**        | `8004` | Redis AOF + SQLite  | Linear campaign + Boss Gabibbo, duel FSM, board faction bonus, UI JSON snapshots, history & crash recovery       | [`duels.yaml`](./docs/openapi/duels.yaml) · [`TODO`](./src/backend/duels/TODO.md)                      |
| **Logger**       | `8005` | MongoDB             | Periodic polling (`GET /internal/logs`) from services, secret sanitization, audit queries                        | [`logger.yaml`](./docs/openapi/logger.yaml) · [`TODO`](./src/backend/logger/TODO.md)                   |
| **Frontend**     | `4173` | None                | Standalone Docker container **outside** the backend Compose network; communicates only with `https://localhost:8443` | [`src/frontend`](./src/frontend) · [`TODO`](./src/frontend/TODO.md)                                    |

---

## Security & Project Conventions

- **Pinned Technology Stack**: all microservices share the exact pinned versions (`==`) defined in [`requirements-common.txt`](./requirements-common.txt) (`Python 3.12`, `fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `PyJWT[crypto]==2.15.1`, `argon2-cffi==25.1.0`, `cryptography==51.0.0`, `httpx==0.29.0`, `aiosqlite==0.22.1`, `redis==8.2.0`, `motor==3.7.1`, `pymongo==4.20.2`).
- **Per-User Encrypted Databases**:
  - `registration.db`: passwords hashed with `Argon2id + pepper`; `user_dek` AES-256-GCM wrapped with a KEK derived from the user's password (`PBKDF2-HMAC-SHA256` + `kdf_salt`) to protect sensitive data at rest.
  - `cards_team.db`, `duels.db`, and active states in `duels-redis`: `AES-256-GCM` encryption at rest with a per-user derived key (`HKDF-SHA256`).
- **Zero Trust & Secure Transport**:
  - All containers run as a non-root user (`USER appuser`) and expose **HTTPS only** using certificates signed by the internal CA.
  - Identity extracted solely from `claims["sub"]` of the verified `RS256` JWT; `/internal/*` endpoints protected with `X-Internal-Service-Token`.
  - Mandatory structural pattern matching (`match ... case`) when processing dictionaries and JSON payloads (see [`GUIDELINE.md`](./GUIDELINE.md)).

---

## Repository Structure

```text
.
├── cards/                      # JSON catalog, card images (including Boss Gabibbo), and graphic templates
├── docs/
│   ├── api-contracts.md        # Full REST specs, game rules, FSM, and testing
│   ├── openapi/                # OpenAPI 3.1 specs for Gateway and 5 microservices
│   ├── bruno/                  # JSON exports of Bruno collections (component + integration)
│   ├── locust/                 # Deliverable copy of locustfile.py
│   └── ci/                     # Copy of GitHub Actions workflow
├── docs_blob/                  # Official course requirements and state machine (game_fsm.txt)
├── src/
│   ├── backend/                # gateway, registration, login, cards_team, duels, logger (app/ + tests/{unit,component}/)
│   └── frontend/               # Standalone SvelteKit 5 + TypeScript application (with TODO.md)
├── scripts/                    # generate_secrets.* and unified test runner run_tests.sh
├── tests/
│   ├── integration/            # End-to-end Bruno integration tests (against Gateway :8443)
│   └── system/                 # System tests (secrets/TLS + Locust performance suite)
├── .githooks/                  # Git pre-commit hook (ruff check + ruff format --check)
├── .github/workflows/ci.yml    # Multi-job CI pipeline: unit-tests -> security-checks + frontend-check
├── GUIDELINE.md                # Uniform technical manual for developers
├── GEMINI.md                   # Operational instructions for AI assistants
├── TODO.md                     # General project checklist through final delivery
└── requirements-common.txt     # Pinned common Python 3.12 versions
```

---

## Get Started & Testing

> [!NOTE]
> The repository is currently in active service implementation based on the architecture, OpenAPI contracts, and [`TODO.md`](./TODO.md) checklists. `docker compose up` and secret generation commands will be operational upon completion of the dedicated Sprint 1 card.

### Prerequisites

- **Docker** & **Docker Compose v2**
- **uv** (Python 3.12 environment and command runner)
- **Node.js 22+** (for local development/checks of the standalone frontend)
- **Bruno** (to run component and integration collections)

### Commands Ready to Run on the Repository

```bash
# TypeScript & SvelteKit check for the standalone frontend
cd src/frontend && npm install && npm run check

# Full pipeline (Stage 1: Ruff + Unit/System -> Stage 2: Bandit + pip-audit)
./scripts/run_tests.sh pipeline

# Or per individual service/component
./scripts/run_tests.sh unit duels
./scripts/run_tests.sh component cards_team

# Locust performance test (with backend running on https://localhost:8443)
uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443
```

### Expected Startup Flow (Backend + Standalone Frontend)

1. **Generate secrets and self-signed TLS certificates** in `./secrets/` (CA, service certs, `RS256` keys, internal tokens, and master keys).
2. **Start the entire backend**:
   ```bash
   docker compose up --build
   ```
3. **Start the standalone frontend** (separate container outside the backend Compose network, connecting to `https://localhost:8443`):
   ```bash
   docker build -t mesa-frontend ./src/frontend
   docker run --rm -p 4173:4173 mesa-frontend
   ```
4. **Verify Bruno suites**:
   - Isolated component tests for the 5 internal services: `src/backend/<service>/tests/component/` (`./scripts/run_tests.sh component all`)
   - End-to-end integration tests through the Gateway: [`tests/integration/`](./tests/integration) (`./scripts/run_tests.sh integration`)

---

## Documentation & Useful Links

- **API Specs & Game Rules**: [`docs/api-contracts.md`](./docs/api-contracts.md)
- **Development Guidelines**: [`GUIDELINE.md`](./GUIDELINE.md)
- **Roadmap & Delivery Checklist**: [`TODO.md`](./TODO.md)
- **Active Trello SCRUM Board**: [MESA Project](https://trello.com/b/VbdTdiHX/mesa-project)

### Project Links (shared by the team)

- [Shared project presentation](https://docs.google.com/presentation/d/15-7VSCgXI962JG6k2QvxUnGT-yVEYgQN0yV3CuSWJ5k/edit?usp=sharing)
- [Shared user stories/acceptance criteria/dependencies sheet](https://docs.google.com/spreadsheets/d/10jLkWbTuTwDqLbmPGDEJy9hcYPic4o-HmIHgzYkTbps/edit?gid=1880381308#gid=1880381308)
- [Card Conjurer site](https://cardconjurer.com/)
- [Trello](https://trello.com/b/VbdTdiHX/mesa-project)

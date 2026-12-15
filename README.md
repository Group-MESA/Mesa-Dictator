# Monster Tamers — MESA Group

[![Course](https://img.shields.io/badge/ASE-2026%2F2027-blue.svg)](./docs_blob/functional_requirements_updated.pdf)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB.svg?logo=python&logoColor=white)](./requirements-common.txt)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.165.1-009688.svg?logo=fastapi&logoColor=white)](./requirements-common.txt)
[![SvelteKit](https://img.shields.io/badge/SvelteKit-5-FF3E00.svg?logo=svelte&logoColor=white)](./src/frontend/package.json)
[![Security](https://img.shields.io/badge/TLS%20%2B%20RS256-Zero%20Trust-success.svg)](./GUIDELINE.md)

University project for **Advanced Software Engineering (2026/2027)** by **MESA Group**: an online collectible card game built on a **secure, containerized microservices architecture free of prohibited architectural smells**, with a **standalone SvelteKit 5 frontend**.

---

## 1. The Team

| Member                 | Primary Role                    | Assigned Components                                                                                                                   |
| :--------------------- | :------------------------------ | :------------------------------------------------------------------------------------------------------------------------------------ |
| **Enrico Fiasco**      | Game Logic, Frontend & CI       | `cards_team`, `duels`, `frontend`, joint CI/CD (`ci.yml`)                                                                             |
| **Simone Infantino**   | Identity & Auth                 | `registration`, `login` (Bloom Filter, Argon2id, JWT RS256)                                                                           |
| **Antonio Tamborrino** | Edge & Integration              | `gateway` (HTTPS, JWT/Revocation, Rate Limit), Locust & E2E                                                                           |
| **Mario Stabile**      | Infra, Observability & Security | `logger` (Pull Scheduler + MongoDB), Infrastructure, Secrets (`secrets/`), `compose.yaml`, Security Analysis & joint CI/CD (`ci.yml`) |

---

## 2. The Game: Monster Tamers

**Monster Tamers** is a turn-based tactical card game (**3 vs 3 on the field + 2 in reserve**), played across a linear 8-stage campaign culminating in the Final Boss encounter.

- **Official Catalog ([`cards/catalog.json`](./cards/catalog.json))**:
  - **20 collectible cards** across **3 power tiers** (`10` Level 1, `6` Level 2, `4` Level 3), balanced `10 DX` and `10 SX`.
  - **1 unobtainable Final Boss card** (`gabibbo` — **Gabibbo Supremo**), with stats ~2.5× higher than Level 3 cards and a dedicated passive skill.
  - Each card has **HP**, **ATK**, **DEF**, **Charisma (`%`)** (buffs allied active cards), and unique passives on Level 3 / Boss cards.
- **Faction & Onboarding (`DX` vs `SX`)**:
  - Upon first initialization, the player picks faction **`DX`** (`+5% ATK`) or **`SX`** (`+5% DEF`) and receives **5 random Level 1 starter cards**.
  - **Homogeneous Board Bonus**: the faction bonus applies **only** when all live cards deployed on the field share the same alignment (`DX` or `SX`).
- **Linear Campaign (`stage_1` → `stage_8` Boss)**:
  - Teams contain exactly **5 distinct owned cards**.
  - Defeating a stage unlocks the next (`highest_unlocked_stage`); unlocked stages are freely repeatable to earn new reward cards (`US-12`).
- **Combat, Match Abandon & Crash-Safe Recovery**:
  - Turn actions: **`ATTACK`**, **`SWAP_CARD`**, **`CHOOSE_CARD`** (on KO replacement), and **`ESCAPE`** (abandon the ongoing match immediately with `outcome = "escaped"` and no reward).
  - Every FSM transition is persisted encrypted in **Redis AOF** + **SQLite checkpoint**, recoverable via `GET /api/v1/duels/active` (`US-25`).

![Duel Finite State Machine and Combat Formulas](./report/img/duels_fsm.svg)

---

## 3. Microservices Architecture

> Detailed system diagrams, request flows, encryption internals, and links to every service's dedicated `ARCHITECTURE.md` + SVG diagram are available in **[`ARCHITECTURE.md`](./ARCHITECTURE.md)** ([`system-architecture.svg`](./docs/architecture/system-architecture.svg)).

![Monster Tamers Global System Architecture](./docs/architecture/system-architecture.svg)

The backend places a stateless **API Gateway** in front of **5 independent internal microservices**, each owning an **isolated datastore persisted exclusively in Docker named volumes** (no _Shared Database_ smell, no database or Redis files stored in the project root) and communicating in a **directed acyclic graph (DAG)** over **self-signed TLS HTTPS**.

![Monster Tamers End-to-End Request Flows](./docs/architecture/request-flows.svg)

| Service          | Port   | Dedicated Datastore | Responsibilities                                                                                                                    | OpenAPI Spec                                            |
| :--------------- | :----- | :------------------ | :---------------------------------------------------------------------------------------------------------------------------------- | :------------------------------------------------------ |
| **API Gateway**  | `8443` | None                | Single public HTTPS entry point, `RS256` JWT + live session revocation check, rate limiting, CORS, security headers, routing        | [`gateway.yaml`](./docs/openapi/gateway.yaml)           |
| **Registration** | `8001` | SQLite + Redis      | Account registration (`Argon2id + pepper`), password-derived `PBKDF2` DEK/KEK encryption at rest, username Bloom Filter             | [`registration.yaml`](./docs/openapi/registration.yaml) |
| **Login**        | `8002` | Redis               | OAuth2 Password Grant (`POST /token`), Bloom Filter pre-check, `RS256` JWT issuance, `jti` revocation (`POST /logout`), JWKS        | [`login.yaml`](./docs/openapi/login.yaml)               |
| **Cards & Team** | `8003` | SQLite + FS         | 20-card catalog + Boss Gabibbo, faction & starters, avatar upload (magic bytes, 2 MiB max), collection, 5-card team validation      | [`cards_team.yaml`](./docs/openapi/cards_team.yaml)     |
| **Duels**        | `8004` | Redis AOF + SQLite  | 8-stage linear campaign + Boss, turn-based FSM, board faction bonus, `DuelStateSnapshot` UI updates, history & crash recovery       | [`duels.yaml`](./docs/openapi/duels.yaml)               |
| **Logger**       | `8005` | MongoDB             | Periodic pull (`GET /internal/logs` every 5 s) from all 5 services, secret redaction, audit log queries                             | [`logger.yaml`](./docs/openapi/logger.yaml)             |
| **Frontend**     | `4173` | None                | Standalone SvelteKit 5 + Tailwind CSS container **outside** the backend Compose network; calls only `https://localhost:8443/api/v1` | [`src/frontend`](./src/frontend)                        |

### Security & Technology Stack

- **Pinned Dependencies**: all backend services share exact `==` pins in [`requirements-common.txt`](./requirements-common.txt) (`Python 3.12`, `fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `PyJWT[crypto]==2.15.1`, `argon2-cffi==25.1.0`, `cryptography==51.0.0`, `httpx==0.29.0`, `aiosqlite==0.22.1`, `redis==8.2.0`, `motor==3.7.1`, `pymongo==4.20.2`).
- **Encryption at Rest (Docker Named Volumes)**: all SQLite, Redis, MongoDB, and avatar datastores are stored exclusively inside Docker-managed named volumes (`compose.yaml`), never inside the project root. `registration` uses Argon2id + pepper and per-user `PBKDF2-HMAC-SHA256` KEK/DEK envelope encryption; `cards_team` and `duels` (SQLite + Redis) use per-user `HKDF-SHA256` + `AES-256-GCM`.
- **Non-Root & HTTPS**: all containers run as non-root (`USER appuser`, UID `10001`), enforce TLS with internal CA-signed certificates, validate `claims["sub"]` from verified `RS256` JWTs, and guard `/internal/*` with `X-Internal-Service-Token`.

---

## 4. Get Started (Clean Clone)

### Prerequisites (Exact Tool Versions)

- **Docker Engine** (`24+`, tested on `29.10.1`) and **Docker Compose v2+**
- **Python `3.12`** managed via **uv** (`uv --version`) — installs pinned runtime & dev tools (`pytest==9.2.0`, `ruff==0.17.6`, `bandit==1.9.4`, `pip-audit==2.10.1`, `locust==2.48.0`)
- **Node.js `22+`** and **npm** — for the standalone SvelteKit 5 frontend and Bruno CLI (`@usebruno/cli`)
- **Bruno** (CLI installed automatically by `make init`, or [Bruno Desktop GUI](https://www.usebruno.com/))
- _(Optional for local container security scans)_ **Trivy** and **Docker Scout** (`v1.30.0`)

### Step 1 — Initialize Environment, Initial Data & TLS Secrets

From a fresh clone at the repository root:

```bash
make init
# Equivalent to: ./scripts/init.sh
```

What this step configures:

- Creates `.venv` (Python `3.12` with [`requirements-common.txt`](./requirements-common.txt) and [`requirements-dev.txt`](./requirements-dev.txt)) and enables `.githooks/pre-commit`.
- Installs `@usebruno/cli` and `src/frontend/node_modules`.
- Runs `./scripts/generate_secrets.sh` to generate a private Root CA (`./secrets/ca.crt`), SAN-bound TLS certificates/keys for all 6 backend services, a `2048-bit` `RS256` JWT keypair, and random 256-bit runtime secrets in `./secrets/backend.env` (gitignored).
- Initial game data ([`cards/catalog.json`](./cards/catalog.json) and [`cards/img/`](./cards/img/)) is baked into `cards_team` and `duels` at image build time; user databases are initialized empty inside Docker named volumes on first startup.

_(If you only want to generate TLS secrets without Python dev tools, run `make secrets`.)_

### Step 2 — Run the Backend (Docker Compose)

```bash
make up
```

Verify that all 10 containers (6 services + 4 datastores) are `healthy`:

```bash
make ps
curl --cacert ./secrets/ca.crt https://localhost:8443/health
# Expected: {"status":"ok","service":"gateway"}
```

Stop the backend while preserving persistent volumes:

```bash
make down
```

### Step 3 — Run the Standalone Frontend

#### Option A — Standalone Docker Container (Outside Backend Compose Network)

```bash
# Build image & start standalone HTTPS container at https://localhost:4173
make frontend-up

# Stop and remove container:
make frontend-down
```

Open **`https://localhost:4173`** in your browser.

#### Option B — One-Command Full Stack (Backend + HTTPS Dev Frontend)

```bash
# Pre-flight checks + backend + HTTPS frontend (:4173)
make start
```

> **First browser access (self-signed TLS)**: open **`https://localhost:8443/health`** in your browser and accept the self-signed certificate until `{"status":"ok","service":"gateway"}` appears (or import `./secrets/ca.crt` into your browser's Trusted Root Certification Authorities).

---

## 5. Running Tests & Security Analyses

All test suites are orchestrated by [`scripts/run_tests.sh`](./scripts/run_tests.sh) and exposed via [`Makefile`](./Makefile).

### 5.1 Unit Tests & Linting

```bash
make lint             # uv run ruff check . && uv run ruff format --check .
make test-unit        # All 360+ pytest unit tests across all 6 services
make test-frontend    # svelte-check + Vitest unit tests + Vite production build
```

### 5.2 Bruno Component Tests (5 Isolated Internal Microservices)

Each of the five internal services (`registration`, `login`, `cards_team`, `duels`, `logger`) has an isolated Bruno collection (`src/backend/<service>/tests/component/`, `108` total requests covering `2xx` valid and `4xx` invalid/boundary cases for every endpoint), plus Bruno-compatible JSON exports in [`docs/bruno/`](./docs/bruno/).

- **Isolated Setup**: `./scripts/run_tests.sh component` invokes `run_component_tests.py` for each service, which launches the service on an ephemeral local HTTPS port with temporary SQLite/fakeredis/mongomock stores, test TLS certificates, pre-signed `RS256` test JWTs (`user_a`, `user_b`), and lightweight local HTTP stubs replacing upstream services.

```bash
# Run all 5 isolated Bruno component suites automatically
make test-component

# Or a single service:
./scripts/run_tests.sh component duels
```

To run manually in **Bruno Desktop GUI**:

1. Import any collection from [`docs/bruno/`](./docs/bruno/) (`component-<service>.json` or `integration-gateway.json`).
2. In Bruno Settings → **CA Certificates**, attach `./secrets/ca.crt` so TLS verification succeeds against `https://localhost:8443` (or local component ports).
3. Select the collection environment (`local` / `gateway`) and run the folder sequentially.

### 5.3 End-to-End Integration & System Tests (Through Gateway `:8443`)

Requires the backend stack running (`make up`):

```bash
# Bruno integration suite (30 requests, 60 assertions) + pytest Gateway integration suite
make test-integration
# Expected: 30/30 Bruno requests passed (60 assertions) + 5/5 pytest integration flows passed

# Offline secrets tests + Live Docker Compose E2E (health, non-root, TLS, US-25 crash recovery, logger pull, Locust smoke)
make test-system
./scripts/run_tests.sh system-live -v
```

### 5.4 Locust Performance Tests (Targeting Gateway Only)

With the backend stack running (`make up`):

```bash
# Launch standalone Locust Web UI container at http://localhost:8089
make locust
# Or locally via uv (headless / Web UI):
uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443
```

Deliverable copy: [`docs/locust/locustfile.py`](./docs/locust/locustfile.py). Full load-testing methodology, host specifications, and experimental results (`~500` concurrent users optimal knee with `p95 <= 500 ms` and `0%` errors under 1 Uvicorn worker/service) are documented in [`docs/performance/README.md`](./docs/performance/README.md).

### 5.5 Security Analyses, CI Workflows & Expected Outcomes

```bash
# Static code analysis (Bandit) + dependency CVE audit (pip-audit) + Trivy
make test-security
# Expected: Bandit 0 High/Medium issues; pip-audit "No known vulnerabilities found"

# Full local CI-like pipeline (Lint -> Unit -> Security -> Integration/System)
make test
# Or with Trivy container scan:
./scripts/run_tests.sh pipeline --with-trivy

# External Docker Scout CVE overview across all 7 developed images + datastores
./scripts/docker_scout.sh
# Expected: 0C 0H 0M 0L across all 6 backend images and mesa-frontend
```

GitHub Actions runs automatically on push/PR in [`.github/workflows/ci.yml`](./.github/workflows/ci.yml) (mirrored in [`docs/ci/ci.yml`](./docs/ci/ci.yml)) across four jobs: `unit-tests` (`ruff` + `367` pytest unit tests) → `security-checks` (`bandit`, `pip-audit`, `trivy fs`, `trivy image`) → `integration-and-system-tests` (live Docker Compose + Bruno + E2E), plus `frontend-check` (`svelte-check`, Vitest, Vite build). Results are viewable in the repository's GitHub **Actions** tab.

---

## 6. Reset, Recovery & Troubleshooting

- **Reset all databases & volumes** (clean state for fresh testing):
  ```bash
  docker compose down -v
  make up
  ```
- **Clean local generated artifacts** (`.venv`, caches, `node_modules`, `secrets/`, and optionally Docker volumes, with interactive confirmation):
  ```bash
  make clean
  ```
- **Regenerate TLS certificates and secrets**:
  ```bash
  make secrets
  # Or force overwrite: ./scripts/generate_secrets.sh --force
  ```
- **Inspect live databases (read-only)**:
  ```bash
  make db
  ```
- **Browser blocks frontend API calls (`Failed to fetch`)**: accept the self-signed certificate by visiting `https://localhost:8443/health` (or import `./secrets/ca.crt`), and ensure the frontend runs on port `4173` (allowed by `ALLOWED_ORIGIN` on `gateway`).
- **`fastapi==0.165.1` + `opentelemetry-api==1.46.0` note**: every `FastAPI(...)` instance explicitly sets `telemetry={"tracing": False, "metrics": False, "logs": False}` to prevent an upstream `TypeError` in `fastapi.telemetry._asgi` while preserving all pinned versions and delegating observability to our dedicated `logger` service.

---

## 7. Repository Structure

```text
.
├── cards/                      # Official 20+1 card catalog JSON, artwork (cards/img/), templates
├── docs/
│   ├── Monster_Tamers_Backlog.xlsx # Completed backlog (Project backlog + Given/When/Then criteria)
│   ├── api-contracts.md        # Full REST contracts, game rules, FSM, and test mapping
│   ├── architecture/           # Global SVG diagrams (system-architecture.svg, request-flows.svg)
│   ├── bruno/                  # Exported Bruno JSON collections (5 component + 1 integration)
│   ├── ci/                     # Copy of GitHub Actions CI workflow (ci.yml)
│   ├── locust/                 # Deliverable copy of locustfile.py
│   ├── openapi/                # OpenAPI 3.1 specs for Gateway and all 5 internal services
│   └── performance/            # Load test report (README.md) + CSV/PNG artifacts (results/)
├── report/                     # Typst source (report.typ), figures (img/), and compiled PDF (report.pdf)
├── scripts/                    # init.sh, start.sh, clean.sh, generate_secrets.*, run_tests.sh, docker_scout.sh, inspect_dbs.sh
├── src/
│   ├── backend/                # gateway, registration, login, cards_team, duels, logger (app/, ARCHITECTURE.md, architecture.svg, tests/)
│   └── frontend/               # Standalone SvelteKit 5 + Tailwind CSS application (Dockerfile, ARCHITECTURE.md, architecture.svg, Vitest suite)
├── tests/
│   ├── integration/            # End-to-end Bruno (30 requests) + pytest Gateway integration suite
│   └── system/                 # Offline secrets tests, live E2E crash-recovery/logger/Locust suite
├── .githooks/                  # Pre-commit hook (ruff check + ruff format --check)
├── .github/workflows/ci.yml    # Automated CI/CD & security scanning pipeline
├── ARCHITECTURE.md             # Global system architecture, diagrams & links to all services
├── compose.yaml                # Backend Docker Compose stack (6 services + 4 datastores in Docker volumes)
├── Makefile                    # Unified CLI shortcuts (make help)
├── GUIDELINE.md                # Developer technical guidelines
├── GEMINI.md                   # AI assistant operational rules
├── REMAINING_TASKS.md          # Remaining pre-submission checklist for main branch delivery
└── requirements-common.txt     # Pinned Python 3.12 stack shared across all backend services
```

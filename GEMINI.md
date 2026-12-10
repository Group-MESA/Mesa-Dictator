# GEMINI.md — Operational Instructions for AI Assistants (Monster Tamers — MESA Group)

You are an AI assistant serving **MESA Group** (Enrico, Simone, Mario, Antonio) for the university project **ASE 2026/2027 — Monster Tamers**.

---

## 1. Mandatory Reading Before Any Activity

Before designing, modifying, or generating code in this repository, always **read and align** with the following canonical project files (all paths are relative to the repository root):
1. [GUIDELINE.md](./GUIDELINE.md) — Developer conventions, ownership, pinned common stack, DB encryption, security, and testing.
2. [docs/api-contracts.md](./docs/api-contracts.md) — Complete architecture, game mechanics, linear campaign + Boss Gabibbo, and detailed REST contracts.
3. [docs/openapi/](./docs/openapi/) — OpenAPI 3.1 specifications for `gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`.
4. [cards/catalog.json](./cards/catalog.json) — Official catalog of the 20 collectible cards + Final Boss card (`gabibbo`) with stats, factions, passives, and images in `./cards/img/`.
5. [docs_blob/game_core_state_machine/game_fsm.txt](./docs_blob/game_core_state_machine/game_fsm.txt) — Official duel state machine (`Setup` $\rightarrow$ `PlayerTurn` $\rightarrow$ ... $\rightarrow$ `ESCAPE`/`AssignReward`/`UnlockNextStage` $\rightarrow$ `GameOver`).
6. [src/frontend/package.json](./src/frontend/package.json) — SvelteKit 5 + TypeScript configuration for the standalone frontend.
7. [WARNING.md](./WARNING.md) — **MANDATORY CRITICAL NOTICE**: runtime incompatibility between `fastapi==0.165.1` and `opentelemetry-api==1.46.0` and the required `telemetry={"tracing": False, "metrics": False, "logs": False}` parameter on every `FastAPI(...)` instance.

---

## 2. Non-Negotiable Constraints (Project Invariants)

### Architecture & Boundaries
- **1 Gateway + 5 Internal Microservices + 1 Standalone Frontend**:
  - `gateway` (Antonio, `:8443`), `registration` (Simone, `:8001`), `login` (Simone, `:8002`), `cards_team` (Enrico, `:8003`), `duels` (Enrico, `:8004`), `logger` (Mario, `:8005`), `frontend` (separate SvelteKit container outside the backend Compose network).
- **Infrastructure, Secrets & Docker Compose**: **Mario** (`scripts/generate_secrets.*`, `secrets/`, `compose.yaml`).
- **NO Shared Database**: no service accesses another service's SQLite, Redis, or MongoDB database.
- **Acyclic DAG**: `gateway -> {registration, login, cards_team, duels}`, `login -> registration` (Bloom Filter + credential verification), `duels -> cards_team`, `logger -> {gateway, registration, login, cards_team, duels}` (**periodic pull** on `GET /internal/logs`, never push to `logger` and never `gateway -> logger`).

### Pinned Technology Stack (DO NOT Modify Versions)
- Use **exclusively** the pinned (`==`) versions listed in Section 2 of [GUIDELINE.md](./GUIDELINE.md) (`Python 3.12`, `fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `email-validator==2.4.0`, `httpx==0.29.0`, `PyJWT[crypto]==2.15.1`, `argon2-cffi==25.1.0`, `cryptography==51.0.0`, `aiosqlite==0.22.1`, `redis==8.2.0`, `pymongo==4.20.2`, `motor==3.7.1`, `python-multipart==0.0.34`, `pytest==9.2.0`, `bandit==1.9.4`, `pip-audit==2.10.1`, `locust==2.48.0`, `ruff==0.17.6`).
- Always run local Python commands with `uv run python` (or `uv run pytest`, `uv run bandit`, `uv run ruff`, etc.).
- **Mandatory `FastAPI(...)` fix** (see [WARNING.md](./WARNING.md)): in all microservices, always instantiate `FastAPI(..., telemetry={"tracing": False, "metrics": False, "logs": False})` to avoid the `TypeError` crash between `fastapi==0.165.1` and `opentelemetry-api==1.46.0` without altering version pins.

### Implementation & Security Rules
- **MANDATORY `match ... case` on dictionaries and JSON**: always use Python 3.12's `match` construct when processing dictionaries or JSON payloads (duel actions, inter-service message parsing, log events, error mapping), avoiding nested `if/elif` chains.
- **Per-User Encrypted Databases**:
  - `registration.db`: Argon2id + pepper passwords; `user_dek` AES-256-GCM wrapped with a key derived from the user's password (`PBKDF2-HMAC-SHA256` + `kdf_salt`) to encrypt sensitive data at rest.
  - `cards_team.db`, `duels.db`, and sensitive Redis states: per-user AES-256-GCM encryption at rest with a per-user derived key (`HKDF-SHA256`).
- **HTTPS & Non-Root**: all containers run as `USER appuser` (non-root) and expose self-signed TLS HTTPS only. No secrets or private keys may be committed to Git.
- **Zero Trust on Identity**: `user_id` read solely from `claims["sub"]` of the verified `RS256` JWT; `/internal/*` endpoints protected with `X-Internal-Service-Token`.

### Canonical Game Rules
- **Faction Bonus**: the chosen faction bonus (`DX`: +5% ATK, `SX`: +5% DEF) applies **only** when all live cards deployed on the field share the same alignment (`DX` or `SX`).
- **Escape (`ESCAPE`)**: no `ABANDON` button; `ESCAPE` is always allowed and **100% guaranteed** (no probability roll), ending the duel with `outcome = "escaped"` and no reward.
- **Linear Encounters + Boss Gabibbo**: progressive sequence `stage_1 -> ... -> stage_7 -> stage_8 (Boss: Gabibbo + 4 Lv.3 cards)`. Defeating a stage unlocks the next (`highest_unlocked_stage`); unlocked stages are freely replayable to earn new reward cards (`US-12`). The Boss card `gabibbo` has 2x/3x stats compared to Lv.3 cards and `obtainable: false`.
- **Crash-Safe Persistence (`US-25`)**: active state persisted on every FSM transition to `duels-redis` (AOF enabled) + encrypted checkpoint in `duels.db`, recoverable via `GET /duels/active`.

---

## 3. Rules for Changes, OpenAPI & Testing

- Any endpoint/payload change must stay synchronized across FastAPI code, [docs/api-contracts.md](./docs/api-contracts.md), and [docs/openapi/](./docs/openapi/).
- Every new endpoint must have unit tests (`./src/backend/<service>/tests/unit/`), Bruno `2xx` + `4xx` component tests (`./src/backend/<service>/tests/component/`), and coverage in integration tests (`./tests/integration/`).
- Integration tests (`./tests/integration/`) and system tests (`./tests/system/`) remain at the root `./tests/`; use `./scripts/run_tests.sh` to run tests from a single service/component up to the full CI pipeline (`unit-tests` first, `security-checks` second).
- Before concluding any code task, always verify `uv run ruff check .`, `uv run ruff format --check .`, `uv run python -m pytest`, `uv run python -m bandit -r src/backend/*/app -ll -ii`, and alignment with the requirements in [docs_blob/](./docs_blob/).
- **Commit per implementation**: after every verified implementation, create a dedicated commit with a clear message describing exactly what was done, letting the [.githooks/pre-commit](./.githooks/pre-commit) hook run (`ruff check` + `ruff format --check`, never `--no-verify`).

# GUIDELINE.md — Monster Tamers Developer Manual (MESA Group)

Official operational and technical guidelines for the team (**Enrico, Simone, Mario, Antonio**) to uniformly develop the **ASE 2026/2027 — Monster Tamers** project.

---

## 1. Architecture & Microservice Ownership

| Service          | Path                       | Port (HTTPS)              | Dedicated Datastore                                           | Owner                       | Responsibilities                                                                                                                                                                                                                                                                 |
| :--------------- | :------------------------- | :------------------------ | :------------------------------------------------------------ | :-------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Gateway**      | `src/backend/gateway`      | `8443` (`localhost:8443`) | None (stateless)                                              | **Antonio**                 | Sole public entry point. Verifies `RS256` JWT signature + revocation on `login`, rate limiting, routing to internal services, exposes `GET /internal/logs` for `logger` pull.                                                                                                    |
| **Registration** | `src/backend/registration` | `8001` (internal)         | `SQLite` + `Redis` (Docker volumes: `registration_db`, `registration_redis_data`) | **Simone**                  | User registration, Argon2id + pepper, user data encryption with password-derived per-user key, username Bloom Filter, credential verification for `login`, event buffer `GET /internal/logs`.                                                                                    |
| **Login**        | `src/backend/login`        | `8002` (internal)         | `Redis` (Docker volume: `login_redis_data`)                                       | **Simone**                  | OAuth2 Password Grant (`POST /token`), Bloom Filter cache from `registration`, credential verification on `registration` if BF positive, `RS256` JWT issuance, `jti` revocation on Redis, JWKS, `GET /internal/logs`.                                                            |
| **Cards & Team** | `src/backend/cards_team`   | `8003` (internal)         | `SQLite` + Avatars (Docker volumes: `cards_team_db`, `cards_team_avatars`)        | **Enrico**                  | 20-card catalog (`cards/catalog.json` + images), `DX`/`SX` faction + 5 Lv.1 starters, avatar (US-04), collection and card history, 5-card team validation, reward/stats updates for `duels`, `GET /internal/logs`.                                                               |
| **Duels**        | `src/backend/duels`        | `8004` (internal)         | `Redis` AOF + `SQLite` (Docker volumes: `duels_redis_data`, `duels_db`)           | **Enrico**                  | Linear encounter campaign (`stage_1`..`stage_7` + `stage_8` Boss), replayable unlocked stages, duel FSM with guaranteed `ESCAPE`, board faction bonus, UI JSON snapshots, crash-safe persistence on Redis AOF + SQLite checkpoint (US-25), SQLite history, `GET /internal/logs`. |
| **Logger**       | `src/backend/logger`       | `8005` (internal)         | `MongoDB` (Docker volume: `logger_mongo_data`)                                    | **Mario**                   | Periodic polling (**pull**) every `5s` on `GET /internal/logs` across services (`gateway`, `registration`, `login`, `cards_team`, `duels`), sanitization and persistence to MongoDB, audit query `GET /logs`.                                                                    |
| **Frontend**     | `src/frontend`             | `4173` (standalone)       | None                                                          | **Enrico** (+ team support) | SvelteKit 5 + TypeScript. Local server with npm run preview/dev; calls **only** `https://localhost:8443` (Gateway).                                                                                                                                                              |

- **Shared Infrastructure, Secrets & Docker Compose (`scripts/generate_secrets.*`, `secrets/`, `compose.yaml`)**: **Mario**.

### Anti-Smell Architectural Rules (Mandatory)

1. **NO Shared Database**: each service accesses only its own SQLite / Redis / MongoDB.
2. **NO Cyclic Dependencies (Acyclic DAG)**:
   - `frontend` $\rightarrow$ `gateway`
   - `gateway` $\rightarrow$ `{registration, login, cards_team, duels}` (Gateway **does not** forward requests to `logger`, avoiding a cycle with `logger`'s pull)
   - `login` $\rightarrow$ `registration` (never vice versa)
   - `duels` $\rightarrow$ `cards_team` (never vice versa)
   - `logger` $\rightarrow$ `{gateway, registration, login, cards_team, duels}` (**periodic pull only** on `GET /internal/logs`; no service ever calls `logger`)
3. **Self-Contained Backend**: `docker compose up` must start the entire backend in a working state independently of the `frontend` container.

---

## 2. Common Technology Stack (Pinned Versions — DO NOT Upgrade)

All backend microservices must use **exactly** these `==` pinned versions (verified for Python `3.12`). Using `>=`, `^`, `~=`, or upgrading individual packages without team-wide alignment is **forbidden**.

### Python 3.12 Backend (common `requirements.txt`)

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

### Testing & Security Tooling (pinned versions)

```text
pytest==9.2.0
bandit==1.9.4
pip-audit==2.10.1
locust==2.48.0
ruff==0.17.6
```

### Pinned Base Docker Images

- Backend services: `python:3.12.8-slim`
- Dedicated Redis instances: `redis:7.4.1-alpine`
- MongoDB (`logger`): `mongo:8.0.4`
- Frontend: `node:22.11.0-alpine`

**Local Python command note**: always use `uv run python` (or `uv run pytest`, `uv run bandit`, etc.).

---

## 3. Core Python Style Rule: Pattern Matching (`match ... case`)

When handling **dictionaries (`dict`) and JSON payloads**, using Python 3.12's **`match ... case`** construct is **mandatory** instead of nested `if / elif / else` chains or deep conditional key lookups.

### Mandatory Example (Duel Actions / Events / JSON Dispatch)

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

The same approach must be used for:

- parsing inter-service JSON responses (`match resp_data: case {"error": ...}: ...`);
- filtering and normalizing logs in `logger`;
- dynamic routing or mapping of events and FSM states.

---

## 4. Mandatory Security & Database Encryption

1. **User-Mode Containers**: every `Dockerfile` must create and run the process as `USER appuser` (`UID/GID 10001`).
2. **HTTPS / TLS on All Ports**: all microservices expose HTTPS only via `uvicorn --ssl-certfile ... --ssl-keyfile ...` with certificates signed by the project CA (`secrets/ca.crt`). No plaintext HTTP ports.
3. **Distributed OAuth2 + `RS256` JWT**:
   - `login` signs JWTs with `secrets/jwt_private.pem`.
   - `gateway` and all internal services verify signature + `exp` locally using `secrets/jwt_public.pem`.
   - `gateway` also checks with `login` (`GET /internal/sessions/{jti}`) that the token has not been revoked in Redis (`logout`, **US-05**).
   - `user_id` must **always** be extracted from `claims["sub"]` of the validated JWT (zero trust in user input).
   - `/internal/*` endpoints protected with the `X-Internal-Service-Token` header.
4. **Per-User Database Encryption (At Rest — Docker Named Volumes)**:
   - All SQLite, Redis, MongoDB, and avatar datastores are persisted exclusively in Docker-managed named volumes (never stored in the project root directory).
   - **`registration` SQLite (`registration_db` Docker volume — Password-Bound Envelope Encryption)**:
     - Passwords are hashed with `Argon2id` + `PEPPER` (verification-only, never reversible).
     - Upon registration, a random 256-bit **per-user DEK** (`AES-256-GCM`) is generated to encrypt sensitive user data in `registration.db` (e.g., `email`, PII metadata).
     - The DEK is encrypted (_wrapped_) with a **KEK derived from the user's password** via `PBKDF2-HMAC-SHA256` (unique per-user `kdf_salt`) + application secret, so the actual decryption key can only be unlocked with the user's password.
   - **`cards_team` / `duels` SQLite & Redis (`cards_team_db`, `duels_db`, `duels_redis_data` Docker volumes)**:
     - All sensitive per-user records/blobs stored in SQLite (`cards_team.db`, `duels.db`) and Redis (`duels-redis`) must be encrypted at rest with **AES-256-GCM** using a per-user key derived via `HKDF-SHA256(ikm=SERVICE_MASTER_KEY, salt=user_id_bytes)` (or with a session/envelope key derived at login and propagated in an encrypted claim/secure context, preserving compatibility with isolated Bruno component tests via a test key).
     - This ensures no `.db` file copied from disk exposes user data or progression in plaintext.
   - **`logger` (MongoDB)**: sanitizes and strips any sensitive fields (`password`, `token`, `authorization`, `secret`, `dek`, `kek`) before persisting events.
5. **Input Validation & SQL Safety**:
   - Pydantic v2 models with `model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)`.
   - Regex whitelist `^[a-zA-Z0-9_]{3,24}$` on `username`.
   - **Strictly parameterized** SQL queries (`?`).
   - Avatar upload (`US-04`): max `2 MiB`, **magic bytes** verification (`PNG`/`JPEG`), saved under a UUID filename.
6. **Static Analysis**: `bandit` (zero High/Medium issues), `pip-audit` (zero known CVEs), `trivy` / `docker scout` (zero fixable Critical/High vulnerabilities).

---

## 5. Standard Service Structure, Errors & Pull Logging

### `src/backend/<service>/` Structure

```text
src/backend/<service>/
├── Dockerfile
├── requirements.txt        # Only pinned == versions from Section 2
├── app/
│   ├── main.py             # FastAPI app, /health, /internal/logs, router
│   ├── config.py           # Env & secrets loader (fail-fast)
│   ├── security.py         # JWT RS256, X-Internal-Service-Token, AES-GCM/HKDF/Argon2id
│   ├── log_buffer.py       # Local ring-buffer/SQLite event store for logger pull
│   ├── schemas.py          # Pydantic v2 models (extra="forbid")
│   ├── routes.py           # REST endpoints
│   ├── service.py          # Pure business logic (match ... case on dict/JSON)
│   └── repository.py       # Parameterized DB access + encryption at rest
├── tests/
│   ├── unit/               # Single-service pytest unit tests
│   └── component/          # Isolated Bruno component tests (internal services)
├── ARCHITECTURE.md         # Service internal architecture documentation
└── architecture.svg        # Service internal architecture diagram
```
*(Persistent SQLite, Redis, MongoDB, and avatar data are managed exclusively by Docker named volumes in `compose.yaml`, never inside the repository directory tree.)*

### Uniform Error Response Format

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

### `logger` Pull Mechanism

- Each service (`gateway`, `registration`, `login`, `cards_team`, `duels`) buffers its audit events in a local thread-safe/async buffer (e.g., max 1,000 events with incremental ID/timestamp) and exposes `GET /internal/logs?since_id=<cursor>&limit=200` protected by `X-Internal-Service-Token`.
- The `logger` service runs a background task every `5` seconds (configurable via `POLL_INTERVAL_SECONDS`) that calls `GET /internal/logs` on each service, persists new events to MongoDB, and updates its per-service cursor.

---

## 6. Testing & Git Workflow

- **Unit Tests (`src/backend/<service>/tests/unit/`)**: per service (`./scripts/run_tests.sh unit <service>` / `uv run python -m pytest src/backend/<service>/tests/unit`) or full suite (`./scripts/run_tests.sh unit all` / `uv run python -m pytest`).
- **Bruno Component Tests (`src/backend/<service>/tests/component/`)**: isolated tests for **all 5 internal services** (`registration`, `login`, `cards_team`, `duels`, `logger`), runnable individually (`./scripts/run_tests.sh component <service>`) or together (`./scripts/run_tests.sh component all`), with at least one `2xx` and one `4xx` case per endpoint.
- **Bruno & Pytest Integration Tests (`tests/integration/`)**: full flow against `https://localhost:8443` (Gateway) via `./scripts/run_tests.sh integration` (30 Bruno requests in `tests/integration/bruno/` + `tests/integration/test_gateway_integration.py`).
- **System & Performance Tests (`tests/system/`)**: offline secrets tests (`./scripts/run_tests.sh system`), live Docker Compose suite (`./scripts/run_tests.sh system-live`: non-root/TLS containers, `US-25` crash recovery, `logger` pull to MongoDB, Locust smoke test), and Locust load test (`tests/system/locust/locustfile.py`) exclusively against `https://localhost:8443`.
- **CI & Local Pipeline**: `./scripts/run_tests.sh pipeline --with-trivy --with-live` and [.github/workflows/ci.yml](./.github/workflows/ci.yml) run sequentially: `unit-tests` (Ruff + offline unit/system) $\rightarrow$ `security-checks` (`bandit -r src/backend/*/app -ll -ii`, `pip-audit` on `requirements-common.txt` and all services, `trivy fs` + `trivy image` on all 6 backend containers) $\rightarrow$ `integration-and-system-tests` (live Docker Compose + Bruno + pytest integration + E2E system + Locust smoke).
- **Lint & Formatting (`Ruff`)**: always check and format Python code with `uv run ruff check .` and `uv run ruff format .` (shared rules in [ruff.toml](./ruff.toml)).
- **Git Pre-Commit Hook**: enable once per clone with `git config core.hooksPath .githooks`; on every `git commit`, [.githooks/pre-commit](./.githooks/pre-commit) automatically runs `ruff check` and `ruff format --check` on staged `.py` files.
- **Git & Commits per Implementation**: never commit directly to `main`. Create a dedicated commit for each implementation with a clear descriptive message explaining what was done. Feature branch $\rightarrow$ PR to `dev` $\rightarrow$ `docker compose up` testing $\rightarrow$ merge to `main` by **December 15**, with updated exports in `docs/`.

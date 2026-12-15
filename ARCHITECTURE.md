# Monster Tamers — Global System Architecture

This document describes the overall architecture of **Monster Tamers** (ASE 2026/2027 — **MESA Group**): a containerized, zero-trust microservices backend fronted by a single stateless HTTPS **API Gateway** and consumed by an isolated **standalone SvelteKit 5 frontend**.

For internal module-level details and dedicated diagrams, refer to each component's own architecture guide:

| Component | Port | Dedicated Datastore | Architecture Guide |
| :--- | :--- | :--- | :--- |
| **API Gateway** | `8443` | None (stateless) | [`src/backend/gateway/ARCHITECTURE.md`](./src/backend/gateway/ARCHITECTURE.md) |
| **Registration** | `8001` | SQLite + Redis | [`src/backend/registration/ARCHITECTURE.md`](./src/backend/registration/ARCHITECTURE.md) |
| **Login** | `8002` | Redis | [`src/backend/login/ARCHITECTURE.md`](./src/backend/login/ARCHITECTURE.md) |
| **Cards & Team** | `8003` | SQLite + Avatar FS | [`src/backend/cards_team/ARCHITECTURE.md`](./src/backend/cards_team/ARCHITECTURE.md) |
| **Duels** | `8004` | Redis AOF + SQLite | [`src/backend/duels/ARCHITECTURE.md`](./src/backend/duels/ARCHITECTURE.md) |
| **Logger** | `8005` | MongoDB 8.0 | [`src/backend/logger/ARCHITECTURE.md`](./src/backend/logger/ARCHITECTURE.md) |
| **Standalone Frontend** | `4173` | None (browser storage only) | [`src/frontend/ARCHITECTURE.md`](./src/frontend/ARCHITECTURE.md) |

---

## 1. High-Level System Topology

![Monster Tamers Global System Architecture](./docs/architecture/system-architecture.svg)

### Core Architectural Invariants

1. **Zero Shared Database & Docker-Managed Volumes**: Every stateful service owns its private datastore(s) stored exclusively in **Docker named volumes** (`registration_db`, `registration_redis_data`, `login_redis_data`, `cards_team_db`, `cards_team_avatars`, `duels_db`, `duels_redis_data`, `logger_mongo_data`) managed by Docker outside the repository root. No database or Redis data files are stored in the project root, and no service ever accesses another service's datastore.
2. **Strict Acyclic DAG (No Cyclic Dependencies)**:
   - `frontend` → `gateway` (public HTTPS `:8443` only)
   - `gateway` → `{registration, login, cards_team, duels}` (never `gateway` → `logger`)
   - `login` → `registration` (Bloom filter sync + credential verification)
   - `duels` → `cards_team` (battle context lookup, reward grant, player stats update)
   - `logger` → `{gateway, registration, login, cards_team, duels}` (**periodic pull** on `GET /internal/logs`, never push)
3. **Standalone Frontend Isolation**: The SvelteKit 5 UI runs in its own container outside `mesa_backend_net` and holds zero business logic, zero database credentials, and zero access to internal ports (`:8001`–`:8005`).
4. **Uniform Pinned Stack**: All 6 backend services run **Python 3.12**, **FastAPI `0.165.1`** (with `telemetry={"tracing": False, "metrics": False, "logs": False}`), **Uvicorn `0.55.0`** (`uvloop` + `httptools`, single worker per service), **Pydantic `2.14.4`**, and **httpx `0.29.0`**.
5. **Pattern Matching Discipline**: Dictionary/JSON routing, FSM actions, error mapping, and log sanitization across all services use Python 3.12 `match ... case` statements to keep branching explicit and readable.

---

## 2. End-to-End Request Flows

![Monster Tamers Core End-to-End Request Flows](./docs/architecture/request-flows.svg)

### 2.1 Identity, Bloom Filter & Session Validation
- **Registration (`POST /api/v1/auth/register`)**: `registration` hashes passwords with **Argon2id + global pepper** in a worker thread, wraps a random per-user **AES-256-GCM DEK** using a **PBKDF2-HMAC-SHA256** key derived from the user's password (`kdf_salt`), encrypts optional email at rest, persists the user in `registration.db`, and updates the username **Bloom Filter** in `registration-redis`.
- **Login (`POST /api/v1/auth/token`)**: `login` checks its cached Bloom Filter in `login-redis` first to fast-reject nonexistent usernames (syncing from `registration` on miss), verifies credentials via `POST /internal/verify-credentials`, mints an **RS256 JWT** (`TTL = 1800 s`, claims `sub`, `username`, `jti`, `iat`, `exp`), and stores the active session `jti` in `login-redis`.
- **Protected Requests**: `gateway` verifies the RS256 signature locally with `jwt_public.pem` and validates live session revocation against `login` (`GET /internal/sessions/{jti}`), accelerated by a bounded `ActiveSessionCache` (`SESSION_CACHE_TTL_SECONDS=5.0`) that is **instantly evicted** on `POST /api/v1/auth/logout`.
- **Zero-Trust Identity Propagation**: Downstream services (`cards_team`, `duels`) independently verify the forwarded RS256 JWT and extract `user_id` exclusively from `claims["sub"]` — never trusting client-supplied IDs or gateway headers alone.

### 2.2 Gameplay Loop, Linear Campaign & Crash-Safe Recovery (`US-25`)
- **Onboarding & Team Management**: New players initialize their faction (`DX` `+5% ATK` or `SX` `+5% DEF`) via `POST /api/v1/player/initialize` and receive 5 random Level 1 starter cards. Teams must contain exactly **5 distinct owned cards**.
- **Duel Setup (`POST /api/v1/duels`)**: `duels` verifies that the requested stage (`stage_1` … `stage_8`, culminating in **Boss Gabibbo Supremo** + 4 Level 3 cards) is unlocked (`<= highest_unlocked_stage`) and fetches the player's authoritative faction and 5 owned cards from `cards_team` via `GET /internal/players/{user_id}/battle-context`.
- **Turn-Based FSM (`POST /api/v1/duels/{id}/action`)**:
  - Actions: `ATTACK`, `SWAP_CARD`, `CHOOSE_CARD` (mandatory replacement after KO when reserves exist), and `ESCAPE` (**100% guaranteed**, no roll, ends duel with `outcome="escaped"` and no reward).
  - **Homogeneous Board Faction Bonus**: Applied only when **all live cards on the active board** share the same alignment (`DX` or `SX`).
  - **UI Sync**: Every action returns a complete `DuelStateSnapshot` JSON so the frontend renders authoritative HP, effective ATK/DEF, active bonuses, and available actions without duplicating game rules.
- **Crash-Safe Persistence (`US-25`)**: On **every FSM transition**, `duels` encrypts the duel state with the user's derived key (`HKDF-SHA256` → `AES-256-GCM`) and writes it to both **`duels-redis`** (`MSET`, AOF `appendfsync everysec`) and **`duels.db`** (encrypted checkpoint). After any disconnect or container crash, `GET /api/v1/duels/active` transparently restores the exact state from Redis or falls back to the SQLite checkpoint.
- **Completion & Rewards**: On victory, `duels` rolls a weighted reward card from the stage's drop table, unlocks `stage_number + 1`, persists the completed battle in encrypted history, and reports the duel outcome and optional reward card to `cards_team` via the idempotent `POST /internal/players/{user_id}/rewards` endpoint (keyed by `duel_id`).

### 2.3 Pull-Based Audit Logging (Observability Plane)
- Every service maintains an in-memory bounded ring buffer (`AuditLogBuffer`) recording structured events with monotonic `seq_id` values in $O(1)$ time.
- Every `5 s`, `logger` (`:8005`) polls `GET /internal/logs?since_id=N` across all 5 services over internal HTTPS using `X-Internal-Service-Token`.
- Events pass through a recursive redaction and key-sanitization pipeline that strips credentials, tokens, and secrets before idempotent bulk insertion into **MongoDB 8.0** (`events` + `poll_cursors` in `mesa_logs`).
- Because producers never push to `logger`, audit outages never block player traffic and the dependency graph remains strictly acyclic.

---

## 3. Security & Encryption-at-Rest Architecture

| Layer | Mechanism | Scope |
| :--- | :--- | :--- |
| **Transport Security** | Self-signed internal Root CA (`secrets/ca.crt`) + per-service TLS certs | All public (`:8443`) and internal (`:8001`–`:8005`) HTTP traffic |
| **Container Hardening** | Non-root `USER appuser` (UID `10001`), `no-new-privileges:true`, pinned images | All 6 backend containers + standalone frontend + 4 datastores |
| **Public Auth** | Asymmetric `RS256` JWT (private key mounted **only** in `login`, public key read-only elsewhere) | All authenticated `/api/v1/*` endpoints |
| **Service-to-Service Auth** | Shared secret header `X-Internal-Service-Token` (constant-time compare) | All `/internal/*` endpoints |
| **Password & Identity at Rest** | `Argon2id` (`19 MiB, t=2, p=1`) + global pepper; `PBKDF2-HMAC-SHA256` KEK wrapping per-user `AES-256-GCM` DEK | `registration.db` |
| **Gameplay & State at Rest** | Per-user key derived via `HKDF-SHA256(master_key, user_id)` + `AES-256-GCM` (random 96-bit nonce per record) | `cards_team.db`, `cards_team_avatars`, `duels.db`, `duels-redis` |
| **Upload & Input Defense** | Magic-byte validation (`PNG`/`JPEG`), 2 MiB hard cap, strict Pydantic v2 schemas, sliding-window rate limits | `gateway`, `cards_team`, all services |

---

## 4. Runtime Concurrency & Performance Design

Course rules enforce **1 Uvicorn worker per microservice**. To sustain high concurrency without multi-worker scaling, the system applies targeted asynchronous optimizations across the hot path (detailed benchmark results in [`docs/performance/README.md`](./docs/performance/README.md)):

- **Event Loop & HTTP Stack**: Every backend container runs Uvicorn with `--loop uvloop --http httptools --no-access-log` and Docker `ulimits.nofile = 65536`.
- **Gateway Edge Efficiency**: Pure ASGI `RequestContextAndSecurityMiddleware` (avoiding `BaseHTTPMiddleware` body buffering), zero-copy `2xx` JSON pass-through, `ActiveSessionCache` (`5 s` TTL + instant logout invalidation), and pooled `httpx.AsyncClient` (`max_connections=1000`, `max_keepalive_connections=200`).
- **SQLite Concurrency (`cards_team`, `duels`)**: `WAL` mode, `PRAGMA synchronous=NORMAL`, `temp_store=MEMORY`, `cache_size=-16000`, plus a **4-connection read-only `aiosqlite` pool** (`PRAGMA query_only=ON`) separated from the serialized write lock.
- **Cryptographic & Static Asset Caching**: Bounded `@lru_cache` on `HKDF-SHA256` per-user key derivation and RSA public-key parsing; full in-RAM caching of `cards/catalog.json` and all 21 card JPEG images (~1.8 MiB) in `cards_team`.
- **Measured Performance (Single Worker per Service)**:
  - **200 concurrent users**: `p50 = 11 ms`, `p95 = 27 ms`, `0.00%` error rate.
  - **~500 concurrent users**: optimal SLA operating point (`p95 <= 500 ms`).
  - **1,000 concurrent users**: `202,183` requests served at `~375 RPS` with `0.0015%` error rate.

---

## 5. Verification & Quality Gates

- **Unit Tests**: `make test-unit` (`367` pytest tests across all 6 backend services) + `make test-frontend` (`svelte-check`, Vitest, Vite build).
- **Isolated Component Tests**: `make test-component` (5 Bruno collections testing every endpoint of `registration`, `login`, `cards_team`, `duels`, and `logger` in isolation).
- **Integration & System Tests**: `make test-integration` (30-request Bruno E2E flow + pytest Gateway suite) and `./scripts/run_tests.sh system-live -v` (TLS, non-root, `US-25` crash recovery, `logger` pull ingestion, Locust smoke).
- **Security & CI**: `ruff`, `bandit`, `pip-audit`, and `trivy` (`fs` + `image`) automated in [`.github/workflows/ci.yml`](./.github/workflows/ci.yml).

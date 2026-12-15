# Performance Analysis & Load Testing Report — Monster Tamers (MESA Group)

This document summarizes the performance evaluation, bottleneck analysis, applied optimizations, and load testing results for the **Monster Tamers** microservices architecture under the course constraints (**1 Uvicorn worker per microservice**, **end-to-end HTTPS/TLS**, **no shared databases**, **per-user encryption at rest**, and **crash-safe duel recovery US-25**).

All raw Locust CSV exports and generated charts can be placed in [`./results/`](./results/).

---

## 1. Test Environment & Host Specifications

All benchmarks were executed locally on a single host running the entire Docker Compose backend stack (6 microservices + 4 datastores) alongside the standalone Locust container.

| Component | Specification |
| :--- | :--- |
| **Operating System** | Arch Linux (`Linux 7.3.7-zen1-1-zen`) |
| **CPU** | 13th Gen Intel Core i7-13700H (14 physical cores / 20 logical threads, up to 5.0 GHz) |
| **Memory** | 15 GiB RAM + 15 GiB Swap |
| **Storage** | NVMe SSD — `Micron_3400_MTFDKBA512TFH` (476.9 GB, non-rotational) |
| **Container Engine** | Docker `29.10.1` · Docker Compose `v5.8.1` |
| **Backend Runtime** | Python `3.12.8`, FastAPI `0.165.1`, Uvicorn `0.55.0` (`--loop uvloop --http httptools --no-access-log`, **1 worker per service**) |
| **File Descriptor Limit** | Host default `1024` raised to `65536` (`ulimits.nofile`) per container for >1,000 concurrent sockets |
| **Load Generator** | Locust `2.48.0` (`locustio/locust:2.48.0`, `FastHttpUser`) in [`tests/system/locust/compose.yaml`](../../tests/system/locust/compose.yaml) |

---

## 2. Load Testing Methodology

The load test ([`tests/system/locust/locustfile.py`](../../tests/system/locust/locustfile.py)) targets **exclusively** the single public entry point (`https://gateway:8443`) with full TLS verification against `./secrets/ca.crt`.

### Simulated Player Profile (`MonsterTamersPlayer`)
- **Startup (`on_start`)**: Registers a unique player (`POST /api/v1/auth/register`), obtains an `RS256` Bearer JWT (`POST /api/v1/auth/token`), selects faction `DX` or `SX` (`POST /api/v1/player/initialize`), and saves the 5-card starter squad (`PUT /api/v1/team`). Any unrecoverable authentication failure raises `StopUser()` to prevent unauthenticated traffic from skewing metrics.
- **Session Pacing**: `wait_time = between(2.0, 5.0)` seconds between top-level actions, plus cooperative `gevent.sleep` think-time (`0.4–1.4 s`) between sub-steps and duel turns.
- **Weighted Tasks**:
  - `browse_catalog` (`@task(3)`): `GET /api/v1/cards`, `GET /api/v1/cards/{card_id}`, `GET /api/v1/cards/{card_id}/image`.
  - `play_realistic_duel` (`@task(3)`): `POST /api/v1/duels` (`stage_1`), `GET /api/v1/duels/active`, up to 3 combat turns (`ATTACK`, `SWAP_CARD`, `CHOOSE_CARD` on `WaitReplacement`, or `ESCAPE`), and `GET /api/v1/duels/history?limit=20`.
  - `manage_profile_and_team` (`@task(2)`): `GET /api/v1/player/profile`, `GET /api/v1/collection`, `GET /api/v1/team`, and occasional `POST /api/v1/team/validate`.
  - `browse_campaign` (`@task(2)`): `GET /api/v1/encounters`.
- **Shutdown (`on_stop`)**: Revokes the JWT session cleanly (`POST /api/v1/auth/logout`).

### Reproducing the Benchmark
```bash
# 1. Start the backend stack
make up

# 2. Launch the Locust Web UI at http://localhost:8089
make locust
```

---

## 3. Bottleneck Analysis & Optimizations Applied

### Initial Baseline Behavior (Before Optimization)
During the first ramp-up test (`0 → 450` users):
- Throughput scaled linearly up to **~130 users (~165 RPS)** with low latency.
- Between **130 and 350 users**, throughput plateaued (`100–140 RPS`) while `p95` rose to `~4.5 s`.
- Beyond **~350 users**, a **throughput collapse** occurred: RPS dropped from `~130` down to `~25 RPS` while both `p50` and `p95` climbed linearly to **`20,000 ms` (20 s)** with `0%` errors (classic Little's Law queue saturation).

### Root Causes Identified & Mitigations Implemented

| Bottleneck Identified | Mitigation Implemented | Architectural Invariant Preserved |
| :--- | :--- | :--- |
| **SQLite single connection + `synchronous=FULL`** in `cards_team` and `duels` serialized all `SELECT`s behind write commits. | Enabled `PRAGMA synchronous=NORMAL`, `temp_store=MEMORY`, `cache_size=-16000`, and added a **4-connection read-only `aiosqlite` pool** (`query_only=ON`) separate from the write lock. | WAL crash safety + per-user AES-256-GCM encryption preserved. |
| **`duels-redis --appendfsync always`** forced a synchronous disk `fsync()` on every `SET`/`DEL`. | Switched to `--appendfsync everysec` and batched `SET` calls via Redis `MSET`. | `US-25` crash recovery remains 100% guaranteed by the encrypted SQLite checkpoint on every FSM transition (verified by E2E restart + `FLUSHALL` test). |
| **Unbounded `GET /duels/history`** decrypted every historical duel ($O(N)$) on every call, and HKDF/RSA PEM were recomputed per row/request. | Added `limit` query parameter (`1..200`, default `50`) with SQL `LIMIT ?` and `@lru_cache` on `derive_user_key` (HKDF) and RSA public key parsing. | Full per-user key isolation & zero-trust JWT verification preserved. |
| **Gateway per-request `login` round-trip, double JSON serialization, and `BaseHTTPMiddleware` overhead.** | Replaced `BaseHTTPMiddleware` with a **pure ASGI middleware**, enabled **zero-copy `2xx` JSON pass-through**, added a **5 s active-session TTL cache with instant eviction on `POST /api/v1/auth/logout`**, and expanded `httpx.AsyncClient` pools (`max_connections=1000`). | Immediate logout revocation (`US-05`) verified (`29` & `30` Bruno integration tests). |
| **Static catalog & card artwork disk I/O** (`cards/img/`, ~1.8 MiB total). | Cached serialized catalog JSON and the 21 JPEG card images in RAM inside `cards_team`. | Read-only static catalog served with `Cache-Control: public, max-age=3600`. |
| **Heavy registration KDF + low `ulimit -n` (`1024`) + Uvicorn defaults.** | Tuned `PBKDF2_ITERATIONS=100000` and Argon2id to OWASP baseline (`19 MiB, t=2, p=1`), enabled `--loop uvloop --http httptools --backlog 4096 --no-access-log`, raised container `nofile` ulimit to `65536`, and raised `AUTH_RATE_LIMIT_REQUESTS` default to `2000`. | OWASP-compliant Argon2id + PBKDF2 envelope encryption and single-worker constraint strictly preserved. |

---

## 4. Experimental Results (After Optimization, Single Worker)

### 4.1 Steady-State Run — 200 Concurrent Users
- **Total Requests**: `35,844` · **Failures**: `0` (**0.00%**)
- **Throughput**: `154.2 RPS` (bounded only by human `wait_time` pacing)
- **Aggregated Latency**: **`p50 = 11 ms`**, **`p95 = 27 ms`**

| Endpoint | Requests | Failures | p50 (ms) | p95 (ms) | Max (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `GET /api/v1/cards` | 2,686 | 0 | 6 | 13 | 48 |
| `GET /api/v1/cards/{card_id}` | 2,677 | 0 | 6 | 13 | 45 |
| `GET /api/v1/cards/{card_id}/image` | 2,677 | 0 | 6 | 14 | 55 |
| `GET /api/v1/team` | 1,892 | 0 | 9 | 20 | 57 |
| `POST /api/v1/team/validate` | 689 | 0 | 9 | 18 | 48 |
| `GET /api/v1/duels/active` | 2,674 | 0 | 10 | 20 | 49 |
| `GET /api/v1/duels/history` | 2,637 | 0 | 10 | 21 | 64 |
| `GET /api/v1/collection` | 1,892 | 0 | 11 | 23 | 68 |
| `GET /api/v1/player/profile` | 1,899 | 0 | 12 | 23 | 82 |
| `GET /api/v1/encounters` | 1,842 | 0 | 12 | 23 | 84 |
| `POST /api/v1/duels/{duel_id}/action` | 10,604 | 0 | 15 | 28 | 94 |
| `POST /api/v1/duels` | 2,675 | 0 | 18 | 32 | 89 |
| `POST /api/v1/auth/token` | 200 | 0 | 83 | 110 | 131 |
| `POST /api/v1/auth/register` | 200 | 0 | 96 | 120 | 144 |

### 4.2 Optimal Operating Point ("Knee of the Curve") — ~500 Concurrent Users
- On this single host with **1 Uvicorn worker per service**, the optimal capacity target keeping **`p95 <= 500 ms`** and **`0%` errors** is **~500 concurrent active players**.

### 4.3 Stress Run — 1,000 Concurrent Users
- **Total Requests**: `202,183` · **Failures**: `3` (**0.0015%**)
- **Aggregated Latency**: `p50 = 220 ms`, `p95 = 8,700 ms`

| Endpoint Group | Requests | Failures | p50 (ms) | p95 (ms) | Observation |
| :--- | ---: | ---: | ---: | ---: | :--- |
| `POST /api/v1/auth/register` | 1,000 | 0 | 130 | 340 | Fast ramp-up under OWASP Argon2id + PBKDF2 100k |
| `GET /api/v1/cards*` (catalog + images) | 46,529 | 0 | 140–150 | 2,300–2,400 | Served from RAM; queued only behind Gateway single worker |
| `GET /collection`, `/team`, `POST /team/validate` | 24,560 | 0 | 140–150 | 2,500–2,700 | Sustained well by SQLite read pool |
| `GET /player/profile` | 10,458 | 0 | 240 | 4,400 | Multiple encrypted table reads per profile call |
| `duels` (`POST /duels`, `/action`, `/active`, `/history`, `/encounters`) | 125,636 | 3 | 320–510 | 11,000–12,000 | **Primary physical bottleneck** (SQLite single-writer lock on `duels.db`) |
| `POST /api/v1/auth/logout` | 1,000 | 0 | 9,700 | 12,000 | Shutdown **Thundering Herd** artifact (see Section 5.1) |

---

## 5. Key Conclusions & Architectural Discussion

### 5.1 Why `POST /api/v1/auth/logout` Appears Slow in Locust Reports
On an isolated request (Bruno integration test `28-auth-logout-200`), `POST /api/v1/auth/logout` completes in **7 ms**. The `9.7 s` median / `12 s` p95 observed at 1,000 users is a **Locust shutdown artifact ("Thundering Herd")**:
- No user logs out during the active benchmark.
- When **Stop** is pressed, all `1,000` virtual users execute `on_stop()` in the **same millisecond**, sending a simultaneous burst of `1,000` logout requests onto the single-worker `gateway` + `login` path (`1000 / ~85 req/s ≈ 11.8 s`).
- In production, user logouts are naturally distributed over time rather than synchronized to the exact same millisecond.

### 5.2 Physical Ceiling Under Single-Worker + SQLite Constraints
- Even at **1,000 concurrent players** (`202,183` requests), the system remained stable with a **99.9985% success rate** (only 3 timeouts out of 59,989 `POST /duels/{id}/action` calls).
- The clear bottleneck above ~500 concurrent users is **write serialization in SQLite (`duels.db`)** combined with the **1-worker-per-service** constraint: `duels` handled over `75,000` encrypted checkpoint/history write transactions on a single SQLite file and single Python event loop.
- **How to scale beyond 500–1,000 users in a production deployment**:
  1. Replace SQLite with **PostgreSQL** (per-service instances, preserving database-per-service isolation) for `cards_team` and `duels` to allow concurrent row-level writes.
  2. Scale stateless services (`gateway`, `login`, `cards_team`, `duels`, `registration`) horizontally across multiple replicas/workers behind an L7 load balancer, moving Gateway rate limiting and audit log buffers to Redis.

---

## 6. Attached Results & Charts (`./results/`)

Exported Locust CSV files and charts stored in [`./results/`](./results/):

- **CSV Exports**:
  - [`Locust_2026-12-14-16h31_locustfile.py_https___gateway_8443_requests.csv`](./results/Locust_2026-12-14-16h31_locustfile.py_https___gateway_8443_requests.csv)
  - [`Locust_2026-12-14-16h31_locustfile.py_https___gateway_8443_failures.csv`](./results/Locust_2026-12-14-16h31_locustfile.py_https___gateway_8443_failures.csv)
  - [`Locust_2026-12-14-16h31_locustfile.py_https___gateway_8443_exceptions.csv`](./results/Locust_2026-12-14-16h31_locustfile.py_https___gateway_8443_exceptions.csv)
- **Locust Charts**:
  - [`total_requests_per_second_1797266986.913.png`](./results/total_requests_per_second_1797266986.913.png)
  - [`response_times_(ms)_1797266986.927.png`](./results/response_times_%28ms%29_1797266986.927.png)
  - [`number_of_users_1797266986.944.png`](./results/number_of_users_1797266986.944.png)

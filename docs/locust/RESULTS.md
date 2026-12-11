# Locust Performance Test Results — API Gateway (`https://localhost:8443`)

Performance benchmark executed with **`locust==2.48.0`** targeting exclusively the public HTTPS API Gateway (`https://localhost:8443`) backed by the complete Docker Compose stack (`gateway`, `registration`, `login`, `cards_team`, `duels`, `logger` + 4 isolated datastores).

---

## 1. Test Configuration & Reproducibility

| Parameter | Value |
| :--- | :--- |
| **Locustfile** | [`tests/system/locust/locustfile.py`](../../tests/system/locust/locustfile.py) (synced copy: [`docs/locust/locustfile.py`](./locustfile.py)) |
| **Target Host** | `https://localhost:8443` (TLS verified via `./secrets/ca.crt`) |
| **Virtual Users (`-u`)** | `10` concurrent `MonsterTamersPlayer` users |
| **Spawn Rate (`-r`)** | `2` users/second |
| **Duration (`--run-time`)** | `60s` |
| **Think Time (`wait_time`)** | `between(1, 2)` seconds |
| **Execution Mode** | Headless CLI (`--headless --only-summary --csv ... --html ...`) |

### Reproducing the Benchmark

```bash
# 1. Start the full backend stack and wait for all containers to become healthy
docker compose up -d --build --wait

# 2. Run the 60-second headless benchmark (exports CSV + HTML report)
uv run locust -f tests/system/locust/locustfile.py \
  --host https://localhost:8443 \
  --headless -u 10 -r 2 --run-time 60s \
  --only-summary \
  --csv /tmp/locust_results \
  --html /tmp/locust_report.html

# Optional: interactive Web UI at http://localhost:8089
uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443
```

*(A short automated smoke run — `-u 2 -r 2 -t 6s` asserting exit code `0` — also executes in CI inside `tests/system/test_system_e2e.py::test_locust_headless_smoke_against_gateway`.)*

---

## 2. Workload & Endpoint Selection

Each simulated player (`MonsterTamersPlayer`) exercises the full end-to-end game loop across all backend microservices behind the Gateway:

1. **Session Setup (`on_start`, once per user)**:
   - `POST /api/v1/auth/register` (`registration`) → unique user creation with Argon2id + DEK/KEK envelope encryption and Bloom Filter update.
   - `POST /api/v1/auth/token` (`login -> registration`) → OAuth2 Password Grant + `RS256` JWT issuance.
   - `POST /api/v1/player/initialize` (`cards_team`) → faction choice (`DX`) + 5 random Lv.1 starter cards.
   - `PUT /api/v1/team` (`cards_team`) → saves the 5-card starter team.
2. **Weighted Gameplay Loop (`@task`)**:
   - **Weight 3 — Public Catalog (`browse_cards`)**: `GET /api/v1/cards`, `GET /api/v1/cards/{card_id}`.
   - **Weight 2 — Authenticated Reads (`view_profile_collection_and_team`)**: `GET /api/v1/player/profile`, `GET /api/v1/collection`, `GET /api/v1/team`.
   - **Weight 2 — Campaign Listing (`list_encounters`)**: `GET /api/v1/encounters`.
   - **Weight 1 — Active Duel & Guaranteed Escape (`short_duel_flow`)**: `POST /api/v1/duels` (`stage_1`), `GET /api/v1/duels/active` (US-25 resume check), `POST /api/v1/duels/{duel_id}/action` (`ATTACK`), `POST /api/v1/duels/{duel_id}/action` (`ESCAPE`, US-21), `GET /api/v1/duels/history`.
3. **Session Teardown (`on_stop`, once per user)**:
   - `POST /api/v1/auth/logout` (`login`) → revokes the active `jti` on `login-redis` (US-05).

---

## 3. Aggregated Metrics (60s Run)

| Metric | Value |
| :--- | :---: |
| **Total Requests** | **809** (across 15 endpoints) |
| **Failed Requests** | **0** |
| **Failure Rate** | **0.00%** |
| **Average Throughput (RPS)** | **13.47 req/s** |
| **Peak Throughput (RPS)** | **16.20 req/s** |
| **Median Latency (`p50`)** | **41 ms** |
| **90th Percentile (`p90`)** | **92 ms** |
| **95th Percentile (`p95`)** | **130 ms** |
| **99th Percentile (`p99`)** | **3200 ms** |
| **Average Latency (`Avg`)** | **122.9 ms** |
| **Min / Max Latency** | **7.2 ms** / **5158.6 ms** |

---

## 4. Per-Endpoint Breakdown

### Public Catalog (`cards_team`)

| Method | Endpoint | Reqs | Fail % | Avg (ms) | Min (ms) | p50 (ms) | p95 (ms) | Max (ms) | RPS |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `GET` | `/api/v1/cards` | 123 | 0.00% | 31.9 | 8.1 | 27 | 69 | 107.7 | 2.05 |
| `GET` | `/api/v1/cards/{card_id}` | 123 | 0.00% | 28.7 | 7.2 | 25 | 58 | 100.8 | 2.05 |

### Player Profile, Collection & Team (`cards_team` + JWT Check)

| Method | Endpoint | Reqs | Fail % | Avg (ms) | Min (ms) | p50 (ms) | p95 (ms) | Max (ms) | RPS |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `POST` | `/api/v1/player/initialize` | 10 | 0.00% | 88.5 | 41.5 | 83 | 150 | 155.0 | 0.17 |
| `PUT` | `/api/v1/team` | 10 | 0.00% | 76.3 | 41.5 | 76 | 120 | 120.3 | 0.17 |
| `GET` | `/api/v1/player/profile` | 74 | 0.00% | 55.2 | 15.6 | 51 | 110 | 159.1 | 1.23 |
| `GET` | `/api/v1/collection` | 74 | 0.00% | 43.0 | 13.8 | 40 | 75 | 102.7 | 1.23 |
| `GET` | `/api/v1/team` | 74 | 0.00% | 40.0 | 12.1 | 35 | 70 | 100.3 | 1.23 |

### Campaign & Duels (`duels` -> `cards_team` + Redis AOF + Encrypted SQLite)

| Method | Endpoint | Reqs | Fail % | Avg (ms) | Min (ms) | p50 (ms) | p95 (ms) | Max (ms) | RPS |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `GET` | `/api/v1/encounters` | 86 | 0.00% | 48.1 | 13.2 | 44 | 92 | 147.5 | 1.43 |
| `POST` | `/api/v1/duels` | 41 | 0.00% | 87.0 | 52.0 | 79 | 150 | 156.2 | 0.68 |
| `GET` | `/api/v1/duels/active` | 41 | 0.00% | 39.8 | 16.6 | 35 | 75 | 94.7 | 0.68 |
| `POST` | `/api/v1/duels/{duel_id}/action` *(ATTACK + ESCAPE)* | 82 | 0.00% | 66.8 | 28.4 | 61 | 110 | 160.3 | 1.36 |
| `GET` | `/api/v1/duels/history` | 41 | 0.00% | 38.0 | 18.6 | 35 | 80 | 88.3 | 0.68 |

### Authentication & Session Management (`registration`, `login`)

| Method | Endpoint | Reqs | Fail % | Avg (ms) | Min (ms) | p50 (ms) | p95 (ms) | Max (ms) | RPS |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `POST` | `/api/v1/auth/register` | 10 | 0.00% | 3068.4 | 1304.2 | 3200 | 5158 | 5158.6 | 0.17 |
| `POST` | `/api/v1/auth/token` | 10 | 0.00% | 2883.1 | 1800.7 | 3000 | 4600 | 4642.8 | 0.17 |
| `POST` | `/api/v1/auth/logout` | 10 | 0.00% | 424.6 | 355.2 | 440 | 467 | 467.7 | 0.17 |

---

## 5. Key Observations

1. **Zero Failures Under Full-Stack Load (`0.00%`)**: All **809 requests** completed cleanly with zero timeouts, HTTP 5xx, or TLS errors, executing **41 full duels** (`start -> active -> ATTACK -> ESCAPE -> history`) and **10 clean JWT revocations** on shutdown.
2. **Low Latency on Gameplay & Catalog Endpoints**:
   - Public catalog reads (`GET /api/v1/cards*`) achieved **25–27 ms** median latency (`p95 <= 69 ms`).
   - Authenticated reads and writes (`profile`, `collection`, `team`, `encounters`, `duels/*`), despite per-request Gateway RS256 verification + `login` revocation check (`GET /internal/sessions/{jti}`) + AES-256-GCM at-rest encryption + Redis AOF persistence on every duel transition, stayed at **35–83 ms** median (`p95 <= 150 ms`).
3. **Intentional Cryptographic Cost on Authentication**:
   - The aggregated `p99` (`3200 ms`) and `Max` (`5158.6 ms`) are entirely driven by the 10 initial `POST /api/v1/auth/register` and `POST /api/v1/auth/token` calls.
   - This latency is **by design**: `registration` computes Argon2id password hashing + PBKDF2-HMAC-SHA256 key derivation to wrap/unwrap per-user AES-256-GCM DEKs, defending against offline brute-force attacks while executing concurrently across 10 users during the 5-second ramp-up.
4. **Gateway Rate Limiter Boundary**:
   - The Gateway enforces a sliding-window per-IP rate limit of **`20 req / 60s`** on `/api/v1/auth/register` and `/api/v1/auth/token`. Running `10` local users from `127.0.0.1` stays below this threshold (`0%` `429`), while `locustfile.py` also includes bounded `Retry-After` backoff for higher-concurrency runs.

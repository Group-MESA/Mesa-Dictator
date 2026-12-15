# Logger Microservice — Internal Architecture

**Service**: `logger` (`src/backend/logger/`)  
**Owner**: Mario Stabile  
**Runtime**: Python 3.12 · FastAPI + Uvicorn (`uvloop`, `httptools`) · HTTPS `:8005` · `USER appuser` (UID/GID `10001`)  
**Datastore**: Dedicated MongoDB database `mesa_logs` (`events` and `poll_cursors` collections)  
**Canonical Contracts**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/logger.yaml](../../../docs/openapi/logger.yaml)

---

## 1. Architectural Diagram

![Logger Internal Architecture](./architecture.svg)

---

## 2. Pull-Based Design & Acyclic DAG Rationale

Unlike push-based logging pipelines where every service sends events to a central collector, the Monster Tamers `logger` service implements a **strictly pull-based architecture**:

```text
logger ──(HTTPS GET /internal/logs)──▶ { gateway, registration, login, cards_team, duels }
```

This design enforces several architectural invariants required by the project:

1. **Strictly Acyclic Service Graph (DAG)**:
   - None of the five domain microservices (`gateway`, `registration`, `login`, `cards_team`, `duels`) ever initiate requests to `logger`.
   - `gateway` never proxies `logger`, eliminating any possibility of circular dependencies (`gateway ↔ logger`).
2. **Fault & Latency Decoupling**:
   - Auth, card management, and duel state transitions remain completely unaffected if `logger` or MongoDB experiences latency, maintenance, or downtime. Upstream services simply buffer their audit events locally and serve them via `GET /internal/logs` when `logger` next polls.
3. **Natural Backpressure & Bounded Ingestion**:
   - `logger` controls its own ingestion rate via `POLL_INTERVAL_SECONDS` (default `5.0s`) and `POLL_BATCH_LIMIT` (default `200`, bounded `1..500`), preventing event bursts from overwhelming MongoDB.
4. **Hardened Runtime Posture**:
   - Runs as non-root `USER appuser` (`10001:10001`) in `python:3.12.8-slim`, serving HTTPS-only on `:8005` with Uvicorn TLS (`logger.crt` / `logger.key`) and `--no-access-log` to avoid leaking tokens to container stdout.
   - Instantiates `FastAPI(..., telemetry={"tracing": False, "metrics": False, "logs": False})` per the repository's pinned-stack compatibility rule (`fastapi==0.165.1` + `opentelemetry-api==1.46.0`).

---

## 3. Internal Module Breakdown

| Module | Primary Responsibility | Key Symbols & Mechanisms |
| :--- | :--- | :--- |
| [`app/main.py`](./app/main.py) | Application factory, FastAPI lifespan, HTTP middleware, and uniform error handling | `create_app()`, `lifespan()`, `request_context_and_security_headers()`, `_resolve_request_id()`, `_error_json_response()` |
| [`app/config.py`](./app/config.py) | Fail-fast environment variable parsing and validation using `match ... case` | `Settings` (frozen Pydantic model), `load_settings()`, `parse_poll_targets()`, `ALLOWED_SERVICES`, `DEFAULT_POLL_TARGETS` |
| [`app/schemas.py`](./app/schemas.py) | Strict Pydantic v2 contracts (`extra="forbid"`) for API payloads and persisted documents | `LogEvent`, `LogsResponse`, `PollNowResponse`, `ServicePollStatus`, `HealthResponse`, `ErrorResponse`, `EVENT_TYPE_PATTERN` |
| [`app/poller.py`](./app/poller.py) | Periodic and on-demand concurrent HTTPS log collector with per-target fault isolation | `LogPoller`, `ServicePollOutcome`, `PollCycleResult`, `poll_once()`, `_poll_target()`, `_run_loop()`, `_format_safe_error()` |
| [`app/sanitizer.py`](./app/sanitizer.py) | Recursive secret/PII redaction, MongoDB key sanitization, and raw event normalization | `normalize_raw_event()`, `sanitize_value()`, `is_sensitive_key()`, `sanitize_string_value()`, `sanitize_mongo_key()` |
| [`app/repository.py`](./app/repository.py) | Asynchronous MongoDB persistence layer (`motor`) and testable repository protocol | `LogRepositoryProtocol`, `MongoLogRepository`, `ensure_indexes()`, `insert_events_idempotent()`, `update_cursor()`, `record_poll_error()`, `query_logs()` |
| [`app/security.py`](./app/security.py) | Constant-time internal token validation, RS256 JWT verification, and structured errors | `AppError`, `AuthPrincipal`, `verify_internal_token()`, `decode_access_jwt()`, `require_internal_token()`, `resolve_logs_principal()` |
| [`app/routes.py`](./app/routes.py) | REST API route handlers for health inspection, log queries, and manual poll triggers | `healthcheck` (`GET /health`), `get_logs` (`GET /logs`), `poll_now` (`POST /logs/poll-now`) |
| [`db/init-logger-user.sh`](./db/init-logger-user.sh) | MongoDB bootstrap script creating the least-privilege non-root `readWrite` app user | Reads `MONGO_DB`, `MONGO_APP_USERNAME`, `MONGO_APP_PASSWORD` via `process.env` inside a quoted heredoc |

### Application Lifespan & Cross-Cutting Controls (`app/main.py`)

- **Dependency Injection**: `create_app(settings=..., repo=..., poller=...)` accepts optional overrides so unit tests can inject an in-memory `LogRepositoryProtocol` or mock `httpx.AsyncClient` without touching MongoDB or the network.
- **Startup (`lifespan`)**:
  1. Loads and validates `Settings` fail-fast via `load_settings()` if not pre-injected.
  2. Reads and caches `jwt_public.pem` in `app.state.jwt_public_key_pem` to avoid per-request disk I/O.
  3. Initializes `MongoLogRepository` and calls `ensure_indexes()`. If MongoDB is still starting up, index creation failure is logged as a warning and automatically retried on the first write.
  4. Starts `LogPoller` when `ENABLE_BACKGROUND_POLLER=true`.
- **Shutdown**: Signals `_stop_event`, awaits graceful drain (canceling only after `poll_timeout_seconds + 1.0s`), closes the owned `httpx.AsyncClient`, and closes the `AsyncIOMotorClient`.
- **Middleware & Exception Handlers**:
  - Validates incoming `X-Request-ID` headers (`1..128` chars, rejecting `\r` and `\n` to prevent header injection) or generates a UUIDv4.
  - Injects defensive HTTP headers on every response (including exception responses): `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Cache-Control: no-store`.
  - Runs `RequestValidationError` details through `sanitize_value()` before returning HTTP `422` so accidentally submitted secrets are never echoed back.
  - Catches unexpected exceptions, logging only `type(exc).__name__` and `request_id` while returning a generic HTTP `500` without tracebacks.

---

## 4. Polling Scheduler & Per-Target Fault Isolation (`app/poller.py`)

### Scheduling & Concurrency Control

- **Background Loop (`_run_loop`)**: Runs as an `asyncio.Task` (`logger-poller-loop`). After completing `poll_once()`, it waits on `asyncio.wait_for(self._stop_event.wait(), timeout=settings.poll_interval_seconds)` (default `5.0s`), allowing shutdown to wake immediately without sleeping until the end of the interval.
- **Cycle Serialization (`asyncio.Lock`)**: Both the periodic loop and manual `POST /logs/poll-now` acquire `self._lock` inside `poll_once()`. This prevents concurrent overlapping cycles from racing on the same target cursors.
- **Concurrent Fan-Out (`asyncio.gather`)**: Within a cycle, all configured targets are polled in parallel via `asyncio.gather(*(self._poll_target(svc, url) for svc, url in targets))`. One slow or unreachable upstream service (bounded by `POLL_TIMEOUT_SECONDS = 3.0s`) cannot delay ingestion from healthy services.
- **TLS & Transport**: A shared `httpx.AsyncClient` is lazily created with `ssl.create_default_context(cafile=str(settings.ca_cert_path))`, verifying every upstream service's TLS certificate against the project CA.

### Per-Target Pull Flow & Write-Ahead Cursor Semantics

For each configured `(service, base_url)` pair, `_poll_target()` executes the following sequence:

1. **Read Cursor**: Calls `repo.get_cursor(service)` (defaults to `0` if never polled).
2. **Pull Batch**: Issues `GET {base_url}/internal/logs?since_id={last_cursor}&limit={poll_batch_limit}` with header `X-Internal-Service-Token`.
3. **Validate Response (`match ... case`)**:
   - Rejects any non-`200` HTTP status.
   - Structural pattern matching validates `{"next_cursor": int(next_cursor), "events": list(raw_events)}` while explicitly rejecting booleans (`not isinstance(next_cursor, bool)`) and negative cursors.
4. **Normalize & Sanitize**: Passes each item through `normalize_raw_event(service, raw_event, ingested_at=ingested_at)`. Malformed individual events return `None` and are skipped without discarding valid events in the same batch.
5. **Persist Before Advancing Cursor**:
   - Inserts sanitized events via `repo.insert_events_idempotent(normalized_events)`.
   - Only **after** the MongoDB write succeeds does it compute `effective_cursor = max(last_cursor, next_cursor)` and persist it via `repo.update_cursor(service, effective_cursor, ingested_at)`.
   - If the process crashes between event insertion and cursor update, the next cycle re-pulls the same range and relies on idempotent deduplication to prevent duplicates.

### Fault Isolation & Safe Error Recording

Any failure inside `_poll_target()` (connection error, TLS error, timeout, HTTP 4xx/5xx, malformed JSON, or repository error) is caught per target:

- Other targets in the same `asyncio.gather()` call continue unaffected.
- `_format_safe_error()` passes the exception string through `sanitize_string_value()` and explicitly scrubs exact occurrences of `INTERNAL_SERVICE_TOKEN` and `MONGO_URI` with `"***"`, truncating to 500 characters.
- `repo.record_poll_error(service, safe_err, attempted_at)` records `last_attempt_at` and `last_error` in `poll_cursors` **without modifying `last_cursor`**, ensuring failed ranges are automatically retried on the next poll cycle and visible via `GET /health`.

---

## 5. Secret & PII Sanitization Rules (`app/sanitizer.py`)

Before any event or error metadata reaches MongoDB (or a `422` response), `sanitizer.py` enforces defense-in-depth scrubbing:

### 1. Recursive Traversal with Depth Guard
`sanitize_value(value, _depth=0)` recursively walks nested dictionaries, lists/tuples, and strings using `match ... case`. Payloads nested deeper than `MAX_SANITIZE_DEPTH = 16` are capped with `"[TRUNCATED]"` to protect against stack exhaustion or deeply nested payload DoS.

### 2. Sensitive Key Detection (`is_sensitive_key`)
Every dictionary key is split on camelCase boundaries (`userPassword` → `user_password`), lowercased, and normalized across non-alphanumeric separators (`-`, `.`, spaces → `_`):

- **Compound sensitive keys** (matched exactly or as underscored segments like `user_access_token_v1`):  
  `private_key`, `master_key`, `wrapped_dek`, `access_token`, `refresh_token`, `api_key`, `set_cookie`, `x_internal_service_token`.
- **Whole-word sensitive tokens**:  
  `password`, `passwd`, `pwd`, `token`, `authorization`, `secret`, `dek`, `kek`, `pepper`, `jwt`, `credential`, `credentials`, `cookie`, `apikey`.
- **False-positive protection**: Matching whole tokens ensures legitimate Monster Tamers domain fields such as `deck` or `deck_size` are **not** erroneously redacted by `dek`.
- Any matching key's entire value (scalar, list, or nested object) is replaced with `MASKED_VALUE = "***"`.

### 3. Inline Credential Redaction (`sanitize_string_value`)
Even under non-sensitive keys (or inside `message` and poll error strings), regex scrubbing removes embedded credentials:
- `(?i)\bBearer\s+\S+` → `Bearer ***`
- `eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+` → `***`

### 4. MongoDB Key Neutralization (`sanitize_mongo_key`)
Every key written into `metadata` has `.` replaced with `_` and any leading `$` prefixed with `_` (e.g., `$where` → `_$where`, `a.b` → `a_b`), neutralizing MongoDB dot-path and operator injection at the storage boundary.

### 5. Authoritative Event Normalization (`normalize_raw_event`)
- **Required fields**: `event_id` (`int >= 0`, non-bool), non-empty `event_type`, and valid ISO-8601 `timestamp` normalized to UTC (`Z` / naive timestamps coerced to `UTC`).
- **Source spoofing prevention**: Any `service` field inside the upstream JSON payload is discarded (`rest.pop("service", None)`); the stored `LogEvent.service` is **always** stamped from the polled target configuration.
- **Extra fields & metadata preservation**: Optional fields (`level` defaulting to `"INFO"`, `user_id`, `request_id`, sanitized `message`) are extracted cleanly. Non-dict `metadata` is wrapped under `{"raw_metadata": ...}`, and any extra top-level keys are sanitized and merged into `metadata`.

---

## 6. MongoDB Collections & Idempotent Deduplication (`app/repository.py`)

### Database Isolation & Credentials
- `logger` owns its own MongoDB instance/database (`mesa_logs`), inaccessible to other microservices.
- [`db/init-logger-user.sh`](./db/init-logger-user.sh) runs at MongoDB container initialization and creates a dedicated non-root user with only `{ role: "readWrite", db: "mesa_logs" }`.
- `MongoLogRepository` configures `AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=2000, tz_aware=True)` so health checks fail fast (2s) when MongoDB is unreachable and all datetimes round-trip as timezone-aware UTC objects.

### Collection 1: `events`
Stores normalized `LogEvent` documents (`service`, `event_id`, `timestamp`, `event_type`, `level`, `user_id`, `request_id`, `message`, `metadata`, `ingested_at`).

| Index Name | Keys & Direction | Options | Purpose |
| :--- | :--- | :--- | :--- |
| `uq_service_event_id` | `(service ASC, event_id ASC)` | `unique=True` | Guarantees cross-cycle idempotency and prevents duplicate log records |
| `idx_user_id` | `(user_id ASC)` | — | Accelerates JWT-scoped `GET /logs` lookups |
| `idx_timestamp_desc` | `(timestamp DESC)` | — | Accelerates global newest-first ordering |
| `idx_event_type` | `(event_type ASC)` | — | Accelerates filtering by `event_type` |
| `idx_user_timestamp` | `(user_id ASC, timestamp DESC)` | — | Compound index covering JWT user-scoped newest-first queries |

#### Two-Stage Idempotent Ingestion (`insert_events_idempotent`)
1. **In-batch deduplication**: Collapses duplicate `(service, event_id)` pairs inside a single pulled batch before issuing any MongoDB command.
2. **Idempotent bulk upsert**: Executes `bulk_write(operations, ordered=False)` where each operation is:
   ```python
   UpdateOne(
       {"service": event.service, "event_id": event.event_id},
       {"$setOnInsert": event.model_dump(mode="python")},
       upsert=True,
   )
   ```
   - Existing documents are left untouched (`$setOnInsert` is a no-op on match).
   - `result.upserted_count` reports the exact count of newly ingested events (excluding duplicates).
   - If `ensure_indexes()` was deferred during startup, `insert_events_idempotent()` ensures all indexes before writing.

### Collection 2: `poll_cursors`
Tracks one checkpoint document per upstream service, keyed by `_id = service`:

```json
{
  "_id": "duels",
  "service": "duels",
  "last_cursor": 1240,
  "last_success_at": "2026-12-14T17:00:00Z",
  "last_attempt_at": "2026-12-14T17:00:00Z",
  "last_error": null
}
```

- **Monotonic Advancement (`update_cursor`)**: Uses MongoDB `$max` on `last_cursor` so cursors can never move backward even across retries, while clearing `last_error` to `None`.
- **Failure Preservation (`record_poll_error`)**: Uses `$set` for `last_attempt_at` and `last_error` plus `$setOnInsert` (`last_cursor: 0`, `last_success_at: null`), guaranteeing that a failed poll never advances or wipes an existing cursor.

### Safe Query Execution (`query_logs`)
- Explicitly casts `user_id`, `service`, and `event_type` to `str` to prevent MongoDB query-operator injection.
- Projects out internal MongoDB `_id` (`{"_id": 0}`), sorts deterministically by `[("timestamp", DESCENDING), ("event_id", DESCENDING)]`, applies `limit` (`1..100`), and re-validates documents into `LogEvent`.

---

## 7. REST Endpoints & Access Control (`app/routes.py`, `app/security.py`)

| Endpoint | Auth Requirement | Status Codes | Behavior |
| :--- | :--- | :--- | :--- |
| `GET /health` | None (internal network probe) | `200`, `503` | Pings MongoDB (`2s` timeout) and merges configured `poll_targets` with stored `poll_cursors`. Returns `status="ok"` (`200`) or `status="degraded"` (`503`) if MongoDB is unreachable. |
| `GET /logs` | `Bearer RS256 JWT` **or** `X-Internal-Service-Token` | `200`, `401`, `422` | Queries `events` filtered by optional `service`, `event_type` (`^[A-Za-z0-9_.:-]{1,128}$`), and `limit` (`1..100`, default `50`). Scope depends on caller principal (below). |
| `POST /logs/poll-now` | `X-Internal-Service-Token` only | `200`, `403` | Acquires `LogPoller._lock` and runs an immediate `poll_once()` cycle across all targets, returning `{polled_services, ingested}`. Used by ops and Bruno component tests. |

### Zero-Trust Principal Resolution on `GET /logs`

`resolve_logs_principal()` in [`app/security.py`](./app/security.py) authenticates requests via Python 3.12 `match ... case` over `(x_internal_service_token, authorization)`:

1. **Internal Service Caller (`X-Internal-Service-Token` header present)**:
   - Compared against `settings.internal_service_token` using `hmac.compare_digest()` to prevent timing attacks.
   - **Valid token**: Returns `AuthPrincipal(kind="internal", user_id=None)` → `GET /logs` queries across **all** users and services.
   - **Invalid token**: Immediately raises `401 UNAUTHORIZED` **without falling back** to any `Authorization: Bearer` header, preventing header-confusion bypasses.
2. **Authenticated User Caller (`Authorization: Bearer <jwt>`, no internal token header)**:
   - `decode_access_jwt()` verifies the `RS256` signature using the cached `jwt_public.pem`, requiring `sub`, `exp`, and `iat` claims and explicitly enforcing `token_type == "access"` (rejecting refresh tokens).
   - Extracts `user_id` strictly from `claims["sub"]` (Zero Trust — no query parameter can override `user_id`).
   - Returns `AuthPrincipal(kind="user", user_id=sub)` → `GET /logs` forces `user_id=sub` in the MongoDB filter so users can inspect only their own audit trail.
3. **Missing or Malformed Credentials**:
   - Raises `401 UNAUTHORIZED` with standard `ErrorResponse` JSON.

---

## 8. Configuration & Verification

### Fail-Fast Configuration Invariants (`app/config.py`)
- Required environment variables (`MONGO_URI`, `CA_CERT_PATH`, `JWT_PUBLIC_KEY_PATH`, `INTERNAL_SERVICE_TOKEN`) must be non-empty, and both certificate/key files must exist on disk at startup (`ConfigurationError` otherwise).
- `POLL_TARGETS` supports both JSON object (`{"gateway": "https://gateway:8443", ...}`) and CSV (`gateway=https://gateway:8443,...`) syntax, strictly validating that every service belongs to `ALLOWED_SERVICES` and uses `https://` with a valid host (HTTP URLs and duplicate keys are rejected).
- Duration values (`POLL_INTERVAL_SECONDS`, `POLL_TIMEOUT_SECONDS`) reject `NaN`, `inf`, and non-positive values; `POLL_BATCH_LIMIT` is bounded to `1..500`.

### Test & Static Analysis Coverage
- **Unit Tests**: `src/backend/logger/tests/unit/` exercises config parsing, sanitization edge cases, JWT/internal auth, poller fault isolation, and repository deduplication via an in-memory `LogRepositoryProtocol`.
- **Component Tests**: `src/backend/logger/tests/component/` (Bruno) verifies live HTTPS `2xx` and `4xx` responses against `GET /health`, `GET /logs`, and `POST /logs/poll-now` with an HTTPS upstream stub.
- **Security & Lint Gates**: Verified with `ruff check`, `ruff format --check`, `bandit -r src/backend/logger/app -ll -ii`, and `pip-audit -r src/backend/logger/requirements.txt`.

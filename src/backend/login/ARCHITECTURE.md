# Login Microservice — Architecture & Internal Design

The **`login`** microservice (`https://login:8002`) is the authentication, token-issuance, and session-lifecycle authority for **Monster Tamers (MESA)**. It implements the **OAuth2 Password Grant** (`US-02`), accelerates non-existent username rejection with a Redis-cached **Bloom Filter** synchronized from `registration`, signs **RS256 JWTs** with a public **JWKS** endpoint for distributed verification, and enforces immediate **JWT revocation on logout** (`US-05`) via atomic Redis transactions.

---

## 1. Architectural Boundaries & System Position

Within the Monster Tamers backend microservices graph, `login` strictly preserves the **acyclic dependency DAG** and **no-shared-database** invariants:

- **Inbound Callers**:
  - `gateway` (`:8443`) proxies public authentication endpoints (`POST /token`, `POST /logout`, `GET /session`, `GET /.well-known/jwks.json`) and queries `GET /internal/sessions/{jti}` to enforce immediate token revocation.
  - `logger` (`:8005`) periodically pulls buffered audit logs via `GET /internal/logs` (`login` never pushes to `logger`).
  - Docker/Compose health probes call `GET /health` over TLS using the project root CA (`ca.crt`).
- **Outbound Dependencies**:
  - `registration` (`https://registration:8001`): `GET /internal/bloom-filter` and `POST /internal/verify-credentials`, authenticated with `X-Internal-Service-Token` and verified against the internal Root CA (`ca.crt`).
  - `login-redis` (`redis://login-redis:6379/0`): dedicated Redis 7.4 Alpine instance storing only `login`'s Bloom filter cache (`bf:snapshot`), active sessions (`session:{jti}`), and revocation tombstones (`revoked:{jti}`).
- **Runtime Hardening**:
  - Runs as non-root `USER appuser` (`uid/gid 10001`) on Python 3.12 with `uvicorn` (`uvloop`, `httptools`, `--no-access-log`) serving **HTTPS only** (`login.crt` / `login.key`).
  - Instantiates `FastAPI(..., telemetry={"tracing": False, "metrics": False, "logs": False})` per the pinned stack workaround for `fastapi==0.165.1` + `opentelemetry-api==1.46.0`.

---

## 2. Internal Architecture Diagram

![Login Internal Architecture](./architecture.svg)

---

## 3. Internal Module Breakdown (`src/backend/login/app/`)

| Module | Primary Symbols | Responsibilities |
| :--- | :--- | :--- |
| `main.py` | `create_app()`, `lifespan()`, `request_context_and_security_headers()` | FastAPI factory with dependency injection hooks for testing, startup/shutdown lifecycle wiring (Redis, `RegistrationBloomClient`, `JWTManager`, `SessionRepository`, `AuditLogBuffer`, `LoginService`, startup Bloom warmup), `X-Request-ID` propagation, security headers (`Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Cache-Control: no-store`), and uniform JSON exception handlers. |
| `config.py` | `Settings`, `load_settings()`, `get_settings()` | Immutable (`frozen=True, slots=True`) configuration loader supporting direct env vars and `*_FILE` secret paths, validating URLs (`redis://`/`rediss://`, `https://`), numeric bounds, secret lengths (`>= 8`), and required TLS/JWT PEM files. Masks `internal_service_token` via `field(repr=False)`. |
| `routes.py` | `router`, `_require_bearer_token()`, `_require_internal_service_token()` | Thin HTTP transport layer declaring all 7 routes, OpenAPI security schemes (`BearerAuth`, `InternalToken`), form/query/path validation, and logging `403` internal authentication rejections into `AuditLogBuffer`. |
| `service.py` | `LoginService`, `UnsupportedGrantTypeError`, `AuditRecorderProtocol` | Application orchestrator coordinating Bloom pre-checks, upstream credential verification, RS256 token issuance, Redis session persistence/revocation, JWKS export, internal status lookups, and audit event emission. |
| `bloom_client.py` | `RegistrationBloomClient`, `CachedBloomSnapshot`, `VerifiedUser`, `compute_bit_positions()`, `bloom_might_contain()` | Manages the Redis-cached Bloom filter snapshot (`bf:snapshot`), local SHA-256 MSB-first bit probing, lock-coalesced TTL & on-miss refreshes, and CA-verified HTTPS calls to `registration:8001`. |
| `security.py` | `JWTManager`, `TokenClaims`, `IssuedToken`, `verify_internal_token()` | Loads and validates the matching RSA keypair, signs/verifies `RS256` JWTs with `match ... case` claim checks, exports RFC 7517 JWKS JSON (`n`, `e`), and performs constant-time `hmac.compare_digest` checks for `X-Internal-Service-Token`. |
| `repository.py` | `SessionRepository`, `SessionRecord`, `InternalSessionState` | Async Redis data-access layer managing `session:{jti}` and `revoked:{jti}` via pipelined reads and atomic `MULTI/EXEC` revocation. |
| `schemas.py` | `TokenResponse`, `SessionInfoResponse`, `LogoutResponse`, `JWKSResponse`, `InternalSessionStatusResponse`, `InternalLogsResponse`, `ErrorResponse` | Strict Pydantic v2 DTOs (`ConfigDict(extra="forbid", str_strip_whitespace=True)`) synchronized with `docs/openapi/login.yaml`. |
| `log_buffer.py` | `AuditLogBuffer`, `_sanitize_metadata()`, `_scrub_string()` | Thread-safe in-memory ring buffer (`deque(maxlen=1000)`) with monotonic `event_id` cursor pagination, recursive sensitive-key stripping, and raw JWT regex redaction. |

---

## 4. OAuth2 Password Grant & Bloom Filter Pre-Check (`POST /token`)

`POST /token` accepts `application/x-www-form-urlencoded` fields (`grant_type="password"`, `username` 3–24 chars, `password` 8–128 chars). Any `grant_type` other than `"password"` raises `UnsupportedGrantTypeError` (`422 VALIDATION_ERROR`).

### 4.1 Local Bloom Filter Probing Algorithm
To match the bitset produced by `registration`, `bloom_client.py` computes $k = \text{hash\_count}$ bit positions over bit array length $m = \text{bit\_size}$ (a positive multiple of 8):

1. For each hash index $i \in \{0, \dots, k - 1\}$:
   $$\text{digest}_i = \text{SHA-256}\big(\texttt{"\{salt\}:\{i\}:\{username\}"}\big)$$
   $$\text{pos}_i = \text{int.from\_bytes}(\text{digest}_i[:8], \text{"big"}) \bmod m$$
2. Each bit position $\text{pos}_i$ is tested in **MSB-first** bit order within `snapshot.bitset`:
   $$\text{byte\_idx} = \lfloor \text{pos}_i / 8 \rfloor, \quad \text{mask} = 1 \ll (7 - (\text{pos}_i \bmod 8))$$
3. If any required bit is `0`, `bloom_might_contain()` returns `False` (definitely absent in that snapshot); if all bits are `1`, it returns `True` (possibly present).

### 4.2 Cache Lifecycle, Lock Coalescing, and Zero False-Negative Refresh
`RegistrationBloomClient` caches the fetched snapshot in `login-redis` under key `bf:snapshot` alongside its `fetched_at` Unix timestamp:

1. **Non-blocking Startup Warmup**: During FastAPI `lifespan` startup, `await active_bloom.warmup()` attempts to prefetch the snapshot from `registration:8001`. If `registration` is temporarily unreachable during boot, startup still succeeds and the first login triggers an on-demand fetch.
2. **TTL Refresh with Lock Coalescing**: On `might_contain_username(username)`, if `bf:snapshot` is missing or `(now - snapshot.fetched_at) >= BF_TTL_SECONDS` (default `5.0s`), the caller acquires `self._refresh_lock` (`asyncio.Lock`). Inside the lock, it checks `_last_refresh_seq` and re-reads Redis so concurrent requests coalesce onto a **single** upstream `GET /internal/bloom-filter` call instead of causing a thundering herd.
3. **False-Negative Elimination on Miss**: A freshly registered user might not exist in a cached snapshot that is still within its 5-second TTL. Therefore, if `bloom_might_contain(snapshot, username)` returns `False` and the snapshot was **not** already refreshed during the current request:
   - `RegistrationBloomClient` acquires `_refresh_lock`, performs **one** coalesced refresh from `registration` (`GET /internal/bloom-filter`), emits `BF_REFRESHED`, and re-evaluates `bloom_might_contain()` against the fresh snapshot.
   - If the username is still absent, `LoginService.authenticate_credentials()` logs `LOGIN_BF_MISS` (`WARNING`) and immediately raises `InvalidCredentialsError` (`401 INVALID_CREDENTIALS`) **without** invoking `POST /internal/verify-credentials` or running Argon2id on `registration`.
4. **Upstream Credential Verification**: On a Bloom positive (true positive or Bloom false positive), `RegistrationBloomClient.verify_credentials()` sends `POST https://registration:8001/internal/verify-credentials` with `{"username", "password"}`, `X-Internal-Service-Token`, and `X-Request-ID`:
   - `200` with `{"valid": True, "user_id": ..., "username": ...}` (matched via `match ... case`) returns `VerifiedUser`.
   - `401` logs `LOGIN_FAILED_CREDENTIALS` (`WARNING`) and raises `InvalidCredentialsError` (`401 INVALID_CREDENTIALS`), keeping the external error identical to a Bloom miss to prevent username enumeration.
   - Network errors, timeouts (`REGISTRATION_TIMEOUT_SECONDS=5.0`), invalid JSON, or unexpected statuses raise `UpstreamServiceError` (`503 UPSTREAM_UNAVAILABLE`).

### 4.3 Token Issuance & Session Creation
Once `VerifiedUser` is returned, `LoginService.login()`:
1. Signs an `RS256` JWT via `JWTManager.issue_access_token(user_id, username)`.
2. Persists the active session in `login-redis` via `SessionRepository.save_session(claims, ttl_seconds=issued.expires_in)`.
3. Records `LOGIN_SUCCESS` (`INFO`, with `user_id`, `request_id`, `username`, `jti` — never the raw JWT).
4. Returns `TokenResponse(access_token, token_type="bearer", expires_in=1800)`.

---

## 5. RS256 JWT Claims & JWKS (`security.py`)

### 5.1 Keypair Validation at Startup
`JWTManager` loads both `jwt_private.pem` and `jwt_public.pem` and immediately asserts that `private_key.public_key().public_numbers() == public_key.public_numbers()`. Any mismatch, non-RSA key, or unreadable PEM file fails fast at startup.

### 5.2 Token Structure
- **JWS Header**:
  ```json
  { "alg": "RS256", "typ": "JWT", "kid": "mesa-rs256-1" }
  ```
- **JWT Payload Claims**:
  | Claim | Type | Description |
  | :--- | :--- | :--- |
  | `sub` | `string` (UUID) | Canonical `user_id` (Zero-Trust identity claim used across all microservices). |
  | `username` | `string` | Authenticated username. |
  | `jti` | `string` (UUIDv4) | Unique token/session identifier used as the Redis lookup key. |
  | `iat` | `integer` | Issued-at Unix timestamp (seconds). |
  | `exp` | `integer` | Expiration Unix timestamp (`iat + JWT_TTL_SECONDS`, default `+1800`). |
  | `token_type` | `"access"` | Fixed token discriminator enforced during verification. |

### 5.3 Verification & Public JWKS Export
- `JWTManager.verify_access_token(token)` enforces `algorithms=["RS256"]`, requires all 6 claims, rejects booleans or blank strings via Python 3.12 `match ... case`, and maps any `PyJWTError` or malformed payload to `InvalidTokenError` (`401 INVALID_TOKEN`).
- `GET /.well-known/jwks.json` calls `JWTManager.build_jwks()`, encoding the RSA public modulus `n` and public exponent `e` as unpadded big-endian Base64URL strings:
  ```json
  {
    "keys": [
      { "kty": "RSA", "use": "sig", "alg": "RS256", "kid": "mesa-rs256-1", "n": "...", "e": "AQAB" }
    ]
  }
  ```
  This enables `gateway`, `cards_team`, and `duels` to verify JWT signatures locally without ever holding the private signing key.

---

## 6. Redis Session Lifecycle & Atomic Revocation (`repository.py`)

Although JWTs are cryptographically self-contained, stateless tokens alone cannot support immediate logout (`US-05`). `SessionRepository` bridges this gap in `login-redis` using two key namespaces:

| Redis Key | Value | TTL | Purpose |
| :--- | :--- | :--- | :--- |
| `bf:snapshot` | JSON (`version`, `bit_size`, `hash_count`, `salt`, `bitset_b64`, `fetched_at`) | None (logical TTL `BF_TTL_SECONDS`) | Cached Bloom filter snapshot shared across requests. |
| `session:{jti}` | JSON (`user_id`, `username`, `jti`, `expires_at`, `active: true`) | `EX = jwt_ttl_seconds` (1800s) | Marks a currently active session; auto-expires with the JWT. |
| `revoked:{jti}` | `"1"` | `EX = max(1, remaining_ttl)` | Revocation tombstone preventing reuse until the JWT expires naturally. |

### 6.1 Active Session Inspection (`GET /session`)
1. `JWTManager.verify_access_token(token)` validates signature, expiration, and claims.
2. `SessionRepository.get_active_session(claims.jti)` executes a single round-trip non-transactional pipeline (`pipeline(transaction=False)`):
   - `GET session:{jti}`
   - `EXISTS revoked:{jti}`
3. If `revoked:{jti}` exists, `session:{jti}` is absent, JSON is malformed, or `active` is `False`, `LoginService.get_session()` raises `InvalidTokenError` (`401 INVALID_TOKEN`).

### 6.2 Atomic Logout Revocation (`POST /logout`)
1. `LoginService.logout()` verifies the JWT and confirms the session is currently active via `get_active_session(claims.jti)` (already-revoked or expired tokens receive `401 INVALID_TOKEN`).
2. `SessionRepository.revoke_session(jti, remaining_ttl=claims.remaining_ttl())` executes a Redis **`MULTI/EXEC` transaction** (`pipeline(transaction=True)`):
   ```text
   MULTI
   SET revoked:{jti} "1" EX max(1, remaining_ttl)
   DEL session:{jti}
   EXEC
   ```
   Using `MULTI/EXEC` guarantees atomicity: no concurrent reader can observe an inconsistent state where `session:{jti}` has been deleted before `revoked:{jti}` is written (or vice versa), and the tombstone automatically self-cleans once the JWT would have expired anyway.
3. Emits a `LOGOUT` audit event (`INFO`, with `user_id`, `request_id`, `username`, `jti`).

### 6.3 Internal Session Verification (`GET /internal/sessions/{jti}`)
Protected by `X-Internal-Service-Token`, this endpoint allows the API Gateway to check whether a verified JWT's `jti` is still active or has been revoked:
- Executes a pipelined `EXISTS session:{jti}` and `EXISTS revoked:{jti}`.
- Computes `revoked = bool(rev_count)` and `active = bool(sess_count) and not revoked`.
- Returns `InternalSessionStatusResponse(jti, active, revoked)`.

---

## 7. Security Controls, Error Handling & Configuration

### 7.1 Constant-Time Internal Auth & Sanitized Errors
- Internal routes (`/internal/sessions/{jti}`, `/internal/logs`) require `X-Internal-Service-Token`, validated with `hmac.compare_digest` in `verify_internal_token()`. Failed calls record `INTERNAL_AUTH_REJECTED` (`WARNING`, with request path and `request_id`) and return `403 INVALID_INTERNAL_TOKEN`.
- Every error returns the canonical `ErrorResponse` envelope (`{"error": {"code", "message", "details", "request_id"}}`) with full security headers attached.
- `RequestValidationError` (`422`) passes through `_sanitize_validation_errors()`, which keeps only `loc`, `msg`, and `type` via `match ... case`, ensuring submitted passwords or malformed bearer tokens are never echoed back in error responses.

### 7.2 Configuration Reference (`config.py`)
| Environment Variable | Default | Constraints / Notes |
| :--- | :--- | :--- |
| `REDIS_URL` | `redis://login-redis:6379/0` | Must use `redis://` or `rediss://` with a host. |
| `REGISTRATION_URL` | `https://registration:8001` | Must use `https://` with no query/fragment; trailing slash stripped. |
| `INTERNAL_SERVICE_TOKEN` / `*_FILE` | *(required)* | Minimum length `8` characters; hidden from `repr()`. |
| `CA_CERT_PATH` | `/app/secrets/ca.crt` | Required when `REQUIRE_TLS_FILES=true`. |
| `TLS_CERT_PATH` / `TLS_KEY_PATH` | `/app/secrets/login.crt`, `.key` | Server TLS cert/key for Uvicorn `:8002`. |
| `JWT_PRIVATE_KEY_PATH` / `JWT_PUBLIC_KEY_PATH` | `/app/secrets/jwt_private.pem`, `jwt_public.pem` | Matching RSA PEM pair; required when `REQUIRE_JWT_KEYS=true`. |
| `JWT_TTL_SECONDS` | `1800` | Integer between `60` and `86400`. |
| `JWT_KEY_ID` / `JWT_KEY_ID_FILE` | `mesa-rs256-1` | Non-empty JWK `kid` header value. |
| `BF_TTL_SECONDS` | `5.0` | Positive finite float controlling Bloom cache refresh interval. |
| `REGISTRATION_TIMEOUT_SECONDS` | `5.0` | Positive finite float for `httpx.AsyncClient` requests to `registration`. |
| `LOG_BUFFER_MAXLEN` | `1000` | Integer `>= 10` for `AuditLogBuffer` capacity. |

---

## 8. Audit Logging & Logger Pull Contract (`log_buffer.py`)

`AuditLogBuffer` maintains an in-memory, thread-safe (`threading.Lock`) ring buffer (`collections.deque(maxlen=log_buffer_maxlen)`) polled by `logger` via `GET /internal/logs?since_id=<cursor>&limit=<1..500>` (default `limit=200`):

- **Cursor Semantics**: Each recorded event receives a strictly increasing integer `event_id` starting at `1`. `read_since(since_id, limit)` returns deep copies of events with `event_id > since_id` (capped at `limit`) and computes `next_cursor = batch[-1]["event_id"]` when non-empty, or `max(since_id, last_id)` when idle.
- **Defense-in-Depth Redaction**:
  - `_is_forbidden_key()` normalizes camelCase and punctuation to strip any metadata key matching sensitive words (`password`, `email`, `dek`, `kek`, `pepper`, `token`, `authorization`, `bearer`, `secret`, `credential(s)`, `jwt`, `apikey`, etc.) or compounds (`access_token`, `private_key`, `internal_service_token`, etc.).
  - `_scrub_string()` replaces any raw JWT pattern (`eyJ....eyJ....`) in messages or metadata strings with `[REDACTED_JWT]`.
  - `_sanitize_value()` bounds recursion at `MAX_METADATA_DEPTH = 8` (`"[TRUNCATED]"`).

| Event Type | Level | Trigger | Recorded Metadata |
| :--- | :--- | :--- | :--- |
| `LOGIN_SUCCESS` | `INFO` | Access token issued & session saved | `username`, `jti` (+ `user_id`) |
| `LOGIN_BF_MISS` | `WARNING` | Username rejected after Bloom pre-check & refresh | `username`, `bf_version` |
| `LOGIN_FAILED_CREDENTIALS` | `WARNING` | Registration rejected credentials (`401`) | `username` |
| `LOGOUT` | `INFO` | Active session atomically revoked in Redis | `username`, `jti` (+ `user_id`) |
| `BF_REFRESHED` | `INFO` | Bloom snapshot refreshed from Registration | `bf_version` |
| `INTERNAL_AUTH_REJECTED` | `WARNING` | Invalid/missing `X-Internal-Service-Token` | `path` |

---

## 9. HTTP API Summary (`docs/openapi/login.yaml`)

| Method & Path | Auth | Success | Error Codes | Description |
| :--- | :--- | :--- | :--- | :--- |
| `GET /health` | None | `200 HealthResponse` | — | Service liveness check (`status: "ok"`, `service: "login"`). |
| `POST /token` | None (Form) | `200 TokenResponse` | `401`, `422`, `503` | OAuth2 Password Grant with Bloom pre-check, RS256 issuance, and Redis session creation (`US-02`). |
| `POST /logout` | `BearerAuth` | `200 LogoutResponse` | `401` | Verifies JWT and atomically revokes `jti` in Redis via `MULTI/EXEC` (`US-05`). |
| `GET /session` | `BearerAuth` | `200 SessionInfoResponse` | `401` | Verifies JWT and checks active/non-revoked session state in Redis. |
| `GET /.well-known/jwks.json` | None | `200 JWKSResponse` | — | Publishes active RSA public key (`kty`, `use`, `alg`, `kid`, `n`, `e`). |
| `GET /internal/sessions/{jti}` | `InternalToken` | `200 InternalSessionStatusResponse` | `403`, `422` | Checks whether `jti` is currently active or revoked in Redis (polled by Gateway). |
| `GET /internal/logs` | `InternalToken` | `200 InternalLogsResponse` | `403`, `422` | Returns sanitized audit events newer than `since_id` (polled by Logger). |

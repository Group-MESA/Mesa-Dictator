# API Gateway — Internal Architecture

## 1. Overview & Architectural Role

The **API Gateway** (`src/backend/gateway/`, port `:8443`) is the **single public HTTPS entry point** to the Monster Tamers backend. All browser requests from the standalone SvelteKit 5 frontend (`:4173`) terminate TLS at the gateway before being authenticated, validated, sanitized, and reverse-proxied to internal microservices over the isolated `mesa_backend_net` Docker bridge network.

### Core Design Properties
- **Acyclic Dependency Graph (DAG):** The gateway forwards traffic exclusively to `registration` (`:8001`), `login` (`:8002`), `cards_team` (`:8003`), and `duels` (`:8004`). It **never** calls `logger` (`:8005`); instead, `logger` periodically pulls audit events from the gateway via `GET /internal/logs`.
- **Stateless Reverse Proxy (No Database):** The gateway owns no persistent datastore. It maintains only bounded, ephemeral in-memory structures (`SlidingWindowRateLimiter`, `ActiveSessionCache`, and `AuditLogBuffer`).
- **High-Concurrency Runtime:** Packaged as a non-root container (`appuser`, UID/GID `10001`, `no-new-privileges:true`) running Uvicorn with `--loop uvloop`, `--http httptools`, `--backlog 4096`, `--no-access-log`, and self-signed TLS (`gateway.crt` / `gateway.key`).
- **Zero-Trust Identity Verification:** Protected routes verify `RS256` access tokens locally with a cached RSA public key and confirm live session status against `login` (with optional short-TTL caching).

![Gateway Internal Architecture](./architecture.svg)

---

## 2. Internal Module Breakdown (`src/backend/gateway/app/`)

| Module | Responsibility | Key Symbols |
| :--- | :--- | :--- |
| `main.py` | FastAPI application factory, lifespan management, middleware ordering, and global exception handlers | `create_app`, `lifespan`, `_initial_cors_origins`, `_sanitize_validation_errors`, `handle_gateway_error`, `handle_validation_error`, `handle_http_exception`, `handle_unhandled_exception` |
| `config.py` | Strict environment loading, secret-file resolution, HTTPS URL validation, and RSA PEM verification | `GatewaySettings`, `ConfigError`, `load_settings`, `_validate_jwt_public_key_pem`, `_load_internal_credential`, `_parse_allowed_origins` |
| `middleware.py` | Pure ASGI middleware for `X-Request-ID`, auth rate limiting, security headers, unhandled error capture, and CORS setup | `RequestContextAndSecurityMiddleware`, `_apply_security_headers`, `_resolve_rate_limit_bucket`, `configure_cors` |
| `routes.py` | Public `/api/v1/*`, `/health`, and `/internal/logs` route handlers, streaming body cap, and reverse-proxy engine | `router`, `_read_request_body`, `_forward_to_upstream`, `_resolve_for_request` |
| `security.py` | FastAPI auth dependencies for internal service tokens and user Bearer JWT + session revocation checks | `require_internal_service_token`, `require_authenticated_user` |
| `service.py` | Core pure logic: structural `match` routing, RS256 JWT decoding, session evaluation, sliding-window rate limiter, TTL session cache, path validation, header sanitization, and error normalization | `GatewayError`, `VerifiedTokenClaims`, `UpstreamRouteTarget`, `resolve_gateway_route`, `decode_and_verify_jwt`, `_load_public_key_object`, `evaluate_session_status`, `SlidingWindowRateLimiter`, `ActiveSessionCache`, `validate_card_id`, `validate_duel_id`, `sanitize_forward_headers`, `normalize_upstream_error` |
| `schemas.py` | Strict Pydantic v2 response models (`extra="forbid"`, `str_strip_whitespace=True`) | `GatewayBaseSchema`, `ErrorDetailSchema`, `ErrorResponseSchema`, `HealthResponseSchema`, `AuditLogEventSchema`, `InternalLogsResponseSchema` |
| `log_buffer.py` | Async-safe bounded ring buffer and recursive secret/PII redaction for audit logs | `AuditLogBuffer`, `sanitize_log_data`, `_is_sensitive_key`, `_sanitize_string`, `_sanitize_mongo_key` |

### Application Lifespan & Connection Pooling (`main.py`)
1. `create_app()` instantiates `FastAPI(..., telemetry={"tracing": False, "metrics": False, "logs": False})` (preventing a known `fastapi==0.165.1` / `opentelemetry-api` mismatch while preserving pinned versions).
2. During `lifespan` startup, `load_settings()` validates all environment variables and secrets fail-fast, initializes `AuditLogBuffer`, `SlidingWindowRateLimiter`, and `ActiveSessionCache`, and creates a single shared `httpx.AsyncClient` with:
   - `verify`: `ssl.create_default_context(cafile=ca_cert_path)` (verifies internal upstream TLS certificates against the project root CA).
   - `limits`: `httpx.Limits(max_connections=1000, max_keepalive_connections=200)`.
   - `timeout`: `httpx.Timeout(upstream_timeout_seconds)` (default `10.0s`).
   - `follow_redirects=False` (prevents open-redirect or SSRF-style upstream redirection).
3. On shutdown, `lifespan` cleanly closes the managed `httpx.AsyncClient`.

---

## 3. End-to-End Request Lifecycle

A client request traverses the following deterministic pipeline:

1. **TLS Ingress (`:8443`):** Uvicorn (`uvloop` + `httptools`) terminates HTTPS using `gateway.crt` and `gateway.key`.
2. **Outer CORS Layer (`CORSMiddleware`):** Registered *after* `RequestContextAndSecurityMiddleware` in `create_app()` so it executes as the **outermost** ASGI wrapper. Consequently, even early rejections (`429 Too Many Requests` or `500 Internal Server Error`) receive valid CORS headers for allowed frontend origins.
3. **Pure ASGI `RequestContextAndSecurityMiddleware` (`middleware.py`):**
   - Implemented directly on the ASGI `(scope, receive, send)` interface (avoiding `BaseHTTPMiddleware` request/response buffering overhead).
   - Validates an incoming `X-Request-ID` against `^[a-zA-Z0-9._-]{1,128}$` or generates a UUIDv4 (`resolve_request_id`), storing it in `scope["state"]["request_id"]`.
   - Checks `_resolve_rate_limit_bucket(method, path)`: if the request targets `POST /api/v1/auth/register` or `POST /api/v1/auth/token`, consults `SlidingWindowRateLimiter`. On overflow, records `GATEWAY_RATE_LIMITED` and short-circuits with `429 RATE_LIMIT_EXCEEDED`, `Retry-After`, and security headers.
   - Wraps `send` with `send_with_security_headers` to inject defensive HTTP headers on every `http.response.start` event.
   - Catches any unexpected exception before response headers start, logs `GATEWAY_INTERNAL_ERROR`, and returns a sanitized `500 INTERNAL_SERVER_ERROR` JSON response.
4. **FastAPI Router & Path Parameter Validation (`routes.py`, `service.py`):**
   - Matches local endpoints (`GET /health`, `GET /internal/logs`) or proxied `/api/v1/*` routes.
   - Static routes (`/api/v1/duels/active`, `/api/v1/duels/history`) are registered *before* parameterized `/api/v1/duels/{duel_id}` to prevent path shadowing.
   - Path parameters are strictly validated before forwarding (`validate_card_id`, `validate_duel_id`), rejecting malformed or traversal-like IDs with `422`.
   - `resolve_gateway_route()` uses Python 3.12 structural `match` to map `(METHOD, path_segments)` into an immutable `UpstreamRouteTarget`.
5. **Authentication Dependency (`security.py`):**
   - Internal endpoint `/internal/logs` runs `require_internal_service_token`.
   - Protected `/api/v1/*` routes run `require_authenticated_user`, which verifies the RS256 Bearer JWT and active session status, storing `VerifiedTokenClaims` on `request.state.user_claims`.
   - On `POST /api/v1/auth/logout`, the route handler immediately calls `session_cache.evict(claims.jti)` before forwarding to `login`.
6. **Reverse Proxy Engine (`_forward_to_upstream` in `routes.py`):**
   - Reads the body via `_read_request_body()` while enforcing `Content-Length` pre-checks and streaming byte caps (`max_request_body_bytes` = 1 MiB default, `max_avatar_upload_bytes` = 2.5 MiB for `PUT /api/v1/player/avatar`).
   - Builds the upstream URL (`upstream_base_url(target.service) + target.upstream_path` + original query string).
   - Sanitizes request headers via `sanitize_forward_headers()` and injects the canonical `X-Request-ID`.
   - Sends the request through the shared `httpx.AsyncClient` pool.
   - Handles responses via structural `match (status_code >= 400, is_binary)`:
     - **4xx / 5xx:** Records `GATEWAY_UPSTREAM_ERROR` when `status_code >= 500`, normalizes the body via `normalize_upstream_error()`, preserves `Retry-After`, `WWW-Authenticate`, and `Allow`, and returns a `JSONResponse`.
     - **204 / 304:** Returns an empty `Response`, preserving `Cache-Control`, `ETag`, and `Last-Modified`.
     - **2xx Binary (`is_binary_response` or `image/*`):** Zero-copy byte passthrough preserving `Cache-Control`, `Content-Disposition`, `ETag`, and `Last-Modified`.
     - **2xx JSON (Zero-Copy Fast Path):** When `"json" in media_type`, forwards `upstream_response.content` directly as `Response(content=..., media_type="application/json")` without deserializing and re-serializing JSON in Python, eliminating CPU overhead under high load.

### Gateway Route Table

| Method & Public Path | Auth | Rate Limit Bucket | Upstream Service & Path | Special Handling |
| :--- | :---: | :---: | :--- | :--- |
| `GET /health` | Public | — | Local (`gateway`) | Returns `{"status": "ok", "service": "gateway"}` |
| `GET /internal/logs` | Internal Token | — | Local (`AuditLogBuffer`) | Polled by `logger`; query `since_id`, `limit` |
| `POST /api/v1/auth/register` | Public | `auth_register` | `registration` `/register` | `Cache-Control: no-store` |
| `POST /api/v1/auth/token` | Public | `auth_token` | `login` `/token` | `Cache-Control: no-store` |
| `POST /api/v1/auth/logout` | Bearer JWT | — | `login` `/logout` | Evicts `claims.jti` from `ActiveSessionCache` |
| `GET /api/v1/auth/session` | Bearer JWT | — | `login` `/session` | `Cache-Control: no-store` |
| `POST /api/v1/player/initialize` | Bearer JWT | — | `cards_team` `/player/initialize` | Default `Cache-Control: no-store` |
| `GET /api/v1/player/profile` | Bearer JWT | — | `cards_team` `/player/profile` | Default `Cache-Control: no-store` |
| `PUT /api/v1/player/avatar` | Bearer JWT | — | `cards_team` `/player/avatar` | Body cap `2.5 MiB` (`2,621,440` bytes) |
| `GET /api/v1/player/avatar` | Bearer JWT | — | `cards_team` `/player/avatar` | Binary passthrough |
| `GET /api/v1/cards` | Public | — | `cards_team` `/cards` | Zero-copy JSON proxy |
| `GET /api/v1/cards/{card_id}` | Public | — | `cards_team` `/cards/{card_id}` | `validate_card_id` regex guard |
| `GET /api/v1/cards/{card_id}/image` | Public | — | `cards_team` `/cards/{card_id}/image` | `validate_card_id` + binary passthrough |
| `GET /api/v1/collection` | Bearer JWT | — | `cards_team` `/collection` | Default `Cache-Control: no-store` |
| `GET /api/v1/team` | Bearer JWT | — | `cards_team` `/team` | Default `Cache-Control: no-store` |
| `PUT /api/v1/team` | Bearer JWT | — | `cards_team` `/team` | Default `Cache-Control: no-store` |
| `PATCH /api/v1/team/swap` | Bearer JWT | — | `cards_team` `/team/swap` | Default `Cache-Control: no-store` |
| `POST /api/v1/team/validate` | Bearer JWT | — | `cards_team` `/team/validate` | Default `Cache-Control: no-store` |
| `GET /api/v1/encounters` | Bearer JWT | — | `duels` `/encounters` | Default `Cache-Control: no-store` |
| `POST /api/v1/duels` | Bearer JWT | — | `duels` `/duels` | Default `Cache-Control: no-store` |
| `GET /api/v1/duels/active` | Bearer JWT | — | `duels` `/duels/active` | Registered before `/{duel_id}` |
| `GET /api/v1/duels/history` | Bearer JWT | — | `duels` `/duels/history` | Registered before `/{duel_id}` |
| `GET /api/v1/duels/history/{duel_id}` | Bearer JWT | — | `duels` `/duels/history/{duel_id}` | `validate_duel_id` UUID guard |
| `GET /api/v1/duels/{duel_id}` | Bearer JWT | — | `duels` `/duels/{duel_id}` | `validate_duel_id` UUID guard |
| `POST /api/v1/duels/{duel_id}/action` | Bearer JWT | — | `duels` `/duels/{duel_id}/action` | `validate_duel_id` UUID guard |

---

## 4. Security Controls

### 4.1 Transport & CORS Hardening
- **TLS Everywhere:** Both client-facing ingress (`:8443`) and internal upstream calls require HTTPS. `config.py` rejects any non-`https://` upstream URL at startup.
- **Explicit CORS Allow-List:** `_parse_allowed_origins()` forbids wildcard `*` origins (`allow_credentials=True` is enabled only for explicit frontend origins). Only `Authorization`, `Content-Type`, `X-Request-ID`, and `Accept` request headers are permitted, and only `X-Request-ID` and `Retry-After` are exposed.

### 4.2 Defensive HTTP Security Headers
`_apply_security_headers()` injects the following headers on every HTTP response:
- `Strict-Transport-Security: max-age=63072000; includeSubDomains`
- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: DENY`
- `Referrer-Policy: no-referrer`
- `X-Request-ID: <correlation-id>`
- `Cache-Control: no-store` (forced on `/api/v1/auth/*` and `/internal/*`; applied via `setdefault` on private player/collection/team/encounters/duels routes so upstream cache directives are respected if explicitly set).

### 4.3 RS256 JWT Verification & Cached Public Key
- `extract_bearer_token()` strictly enforces the `Bearer <token>` two-part scheme (`401 MISSING_TOKEN` / `401 INVALID_AUTH_HEADER`).
- `_load_public_key_object()` caches the parsed `cryptography` RSA public key via `@lru_cache(maxsize=16)`, avoiding repeated PEM parsing on every request.
- `decode_and_verify_jwt()` pins `algorithms=["RS256"]` (blocking `none` and HS256 algorithm confusion attacks), requires `sub`, `jti`, `exp`, and `iat`, and validates via Python 3.12 `match` that `token_type == "access"`, `sub`/`jti` are non-empty strings, and `exp`/`iat` are numeric (excluding `bool`).
- `jti` is further guarded against length (`> 128`) and path-traversal characters (`/`, `\`, `..`) and URL-encoded with `urllib.parse.quote(claims.jti, safe="")` before constructing `/internal/sessions/{jti}`.

### 4.4 Header Sanitization & Spoofing Prevention
`sanitize_forward_headers()` neutralizes hop-by-hop smuggling and internal privilege escalation:
- Strips all RFC hop-by-hop headers (`host`, `connection`, `keep-alive`, `proxy-authenticate`, `proxy-authorization`, `te`, `trailers`, `transfer-encoding`, `upgrade`, `content-length`) plus any header names listed dynamically in an incoming `Connection` header.
- Strips every header beginning with `x-internal-` (case-insensitive), ensuring external clients can **never** inject or spoof `X-Internal-Service-Token`.
- Drops any header containing non-ASCII or control characters (`_is_safe_ascii_header`), preventing CRLF/header injection.
- Overwrites `X-Request-ID` with the validated/generated correlation ID.

### 4.5 Sliding-Window Rate Limiting
`SlidingWindowRateLimiter` protects public authentication entry points (`POST /api/v1/auth/register` and `POST /api/v1/auth/token`) against brute-force and credential-stuffing attacks:
- Tracks per-`(client_ip, route_bucket)` monotonic timestamps in a `collections.deque` guarded by `threading.Lock`.
- Evicts expired timestamps outside `window_seconds`; when `len(timestamps) >= max_requests`, returns `(False, retry_after)` where `retry_after = max(1, ceil(window_seconds - (now - oldest)))`.
- Bounded memory (`max_buckets = 10_000`): prunes stale buckets when full and falls back to evicting the oldest insertion-ordered key, preventing memory exhaustion from spoofed source IPs.

### 4.6 Payload Size & Path Traversal Guards
- **Streaming Body Cap (`_read_request_body`):** Rejects invalid/negative `Content-Length` (`400 INVALID_CONTENT_LENGTH`), fast-fails declared lengths above the limit (`413 PAYLOAD_TOO_LARGE`), and counts streamed chunks to defend against chunked-encoding bypasses (`1 MiB` default, `2.5 MiB` for avatars).
- **Path Validators:** `validate_card_id()` enforces `^[a-zA-Z0-9_-]{1,64}$` and blocks `..`, `/`, `\`; `validate_duel_id()` parses and canonicalizes UUID strings, rejecting invalid values with `422`.
- **Internal Service Token:** `verify_internal_token()` uses `hmac.compare_digest` over UTF-8 bytes to prevent timing side-channels (`403 FORBIDDEN_INTERNAL` on mismatch).

---

## 5. Session TTL Cache & Logout Eviction

To preserve strict revocation semantics without incurring an internal HTTP round-trip to `login` on every protected game request, `require_authenticated_user` integrates `ActiveSessionCache` (`service.py`):

1. **Lookup (`is_active(jti)`):**
   - If `ttl_seconds <= 0.0`, the cache is disabled and every request queries `login` directly. (This is the code default in `GatewaySettings` so unit/component tests exercise live verification unless explicitly enabled; `compose.yaml` sets `SESSION_CACHE_TTL_SECONDS=5.0`.)
   - Checks the cached monotonic deadline; expired entries are lazily popped and treated as a miss.
2. **Cache Miss Fallback (`GET /internal/sessions/{jti}`):**
   - Calls `login` with `X-Internal-Service-Token` and `X-Request-ID`.
   - Passes `(status_code, payload, expected_jti=claims.jti)` to `evaluate_session_status()`, which **fails closed**:
     - `200` with `active == True`, `revoked == False`, and matching `jti` -> allowed.
     - `200` with `active == False` or `revoked == True` -> evicts `jti`, logs `GATEWAY_SESSION_REVOKED`, raises `401 SESSION_REVOKED`.
     - Any non-`200` status, malformed JSON, or mismatched `jti` -> logs `GATEWAY_UPSTREAM_ERROR`, raises `502 AUTH_UPSTREAM_ERROR`.
     - Network timeout -> `504 UPSTREAM_TIMEOUT`; connection error -> `502 AUTH_UPSTREAM_ERROR`.
3. **Cache Population (`mark_active(jti, token_exp=claims.exp)`):**
   - Computes `remaining = token_exp - wall_clock()` and caches `jti` until `monotonic() + min(ttl_seconds, remaining)`, guaranteeing a cached entry can **never** outlive the JWT's `exp`.
   - Enforces `max_entries = 10_000` by pruning expired entries first and evicting the oldest entry if still full.
4. **Instant Logout Eviction (`evict(jti)`):**
   - `POST /api/v1/auth/logout` immediately calls `session_cache.evict(claims.jti)` before forwarding to `login`.
   - Any subsequent request carrying that token misses the cache and is immediately rejected by `login` with `401 SESSION_REVOKED` (0 ms revocation lag for gateway-routed logouts; at most `SESSION_CACHE_TTL_SECONDS` = 5 s for out-of-band revocations).

---

## 6. Error Normalization & Resilience

All error responses returned by the gateway conform to a single canonical JSON envelope (`ErrorResponseSchema`):

```json
{
  "error": {
    "code": "MACHINE_READABLE_CODE",
    "message": "Human-readable explanation.",
    "details": null,
    "request_id": "550e8400-e29b-41d4-a716-446655440000"
  }
}
```

### Normalization Rules (`normalize_upstream_error` in `service.py`)
Using Python 3.12 structural `match`, upstream `4xx`/`5xx` payloads and Starlette HTTP exceptions are normalized as follows:
1. **Already Canonical (`{"error": {"code": str, "message": str, ...}}`):** Preserved cleanly; missing/blank `request_id` is backfilled with the gateway's `request_id`.
2. **FastAPI String Detail (`{"detail": str}`):** Mapped to `_default_error_code(status_code)` (e.g., `404 -> NOT_FOUND`, `409 -> CONFLICT`, `429 -> RATE_LIMIT_EXCEEDED`).
3. **Pydantic List Detail (`{"detail": list}`):** Mapped to `VALIDATION_ERROR` (for `422`) or default status code with `details={"errors": items}`.
4. **Structured Dict Detail (`{"detail": dict}`):** Extracts optional `code`/`message` keys and attaches the dict as `details`.
5. **Non-JSON / Fallback:** Emits `_default_error_code(status_code)` with `"Upstream service returned HTTP <status>."`.

### Input-Safe Validation Errors & Fault Mapping
- **Sanitized 422 Responses:** `handle_validation_error` passes `exc.errors()` through `_sanitize_validation_errors()`, retaining only `loc`, `msg`, and `type` so raw user input (potentially containing passwords or tokens) is never echoed back.
- **Upstream Fault Isolation:** `httpx.TimeoutException` maps to `504 UPSTREAM_TIMEOUT`; `httpx.RequestError` maps to `502 UPSTREAM_UNAVAILABLE` (proxy routes) or `502 AUTH_UPSTREAM_ERROR` (session verification).

---

## 7. Audit Log Buffer & Pull Observability

In accordance with the acyclic architecture, the gateway buffers structured security and operational events in memory (`AuditLogBuffer` in `log_buffer.py`) and exposes them for periodic pull by `logger` (`POLL_INTERVAL_SECONDS=5`):

- **Pull Endpoint:** `GET /internal/logs?since_id=<int>=0&limit=<int 1..500>` (protected by `require_internal_service_token`). Returns `{service, next_cursor, events[]}` where `next_cursor` is the highest `event_id` returned (or `since_id` when empty).
- **Concurrency & Bounds:** Protected by an `asyncio.Lock`, backed by `deque(maxlen=log_buffer_maxlen)` (default `1000`), assigning a monotonically increasing `event_id` and UTC ISO-8601 `Z` timestamp to every event.
- **Defense-in-Depth Redaction (`sanitize_log_data`):**
  - Traverses nested dicts/lists up to `MAX_SANITIZE_DEPTH = 16` (`"[TRUNCATED]"` beyond).
  - Masks values under sensitive keys (`password`, `token`, `authorization`, `secret`, `dek`, `kek`, `pepper`, `jwt`, `private_key`, `x_internal_service_token`, etc.) using camelCase/separator word-boundary tokenization so benign domain keys like `"deck"` are **not** falsely masked.
  - Redacts inline `Bearer <token>` and `eyJ...` JWT patterns in strings (`_sanitize_string`).
  - Normalizes metadata keys for MongoDB compatibility (`"." -> "_"`, leading `"$" -> "_$"`).

### Emitted Audit Event Types

| Event Type | Level | Trigger |
| :--- | :---: | :--- |
| `GATEWAY_RATE_LIMITED` | `WARNING` | Client IP exceeded sliding-window limit on `/api/v1/auth/register` or `/api/v1/auth/token` |
| `GATEWAY_INTERNAL_AUTH_REJECTED` | `WARNING` | Missing or invalid `X-Internal-Service-Token` on `/internal/logs` |
| `GATEWAY_AUTH_REJECTED` | `WARNING` | Missing/malformed Bearer header, invalid/expired RS256 JWT, or malformed `jti` claim |
| `GATEWAY_SESSION_REVOKED` | `WARNING` | `login` reported session inactive or revoked (`401 SESSION_REVOKED`) |
| `GATEWAY_UPSTREAM_ERROR` | `ERROR` | Upstream timeout (`504`), connection failure (`502`), upstream `5xx`, or malformed `login` session response |
| `GATEWAY_INTERNAL_ERROR` | `ERROR` | Unhandled exception caught by `RequestContextAndSecurityMiddleware` |

---

## 8. Configuration Variables

All settings are parsed and validated by `load_settings()` (`src/backend/gateway/app/config.py`). Invalid or missing required values raise `ConfigError` at startup.

| Variable | Type | Code Default | `compose.yaml` Value | Purpose & Validation |
| :--- | :---: | :--- | :--- | :--- |
| `SERVICE_NAME` | `str` | `"gateway"` | `"gateway"` | Service identifier in `/health` and audit log events |
| `PORT` | `int` | `8443` | `8443` | Listening HTTPS port (`1..65535`) |
| `REGISTRATION_URL` | `str` | `https://registration:8001` | `https://registration:8001` | Upstream Registration base URL (must be `https://`) |
| `LOGIN_URL` | `str` | `https://login:8002` | `https://login:8002` | Upstream Login base URL (must be `https://`) |
| `CARDS_TEAM_URL` | `str` | `https://cards_team:8003` | `https://cards_team:8003` | Upstream Cards & Team base URL (must be `https://`) |
| `DUELS_URL` | `str` | `https://duels:8004` | `https://duels:8004` | Upstream Duels base URL (must be `https://`) |
| `CA_CERT_PATH` | `Path` | `/app/secrets/ca.crt` | `/app/secrets/ca.crt` | Project CA bundle for verifying upstream TLS (must exist) |
| `TLS_CERT_PATH` | `Path` | `/app/secrets/gateway.crt` | `/app/secrets/gateway.crt` | Gateway TLS server certificate (used by Uvicorn) |
| `TLS_KEY_PATH` | `Path` | `/app/secrets/gateway.key` | `/app/secrets/gateway.key` | Gateway TLS server private key (used by Uvicorn) |
| `JWT_PUBLIC_KEY_PATH` | `Path` | `/app/secrets/jwt_public.pem` | `/app/secrets/jwt_public.pem` | RSA public key PEM file for RS256 verification |
| `JWT_PUBLIC_KEY_PEM` | `str` | `""` | *(unset; uses file)* | Optional inline RSA public key PEM (takes precedence over file) |
| `INTERNAL_SERVICE_TOKEN` | `str` | *(required)* | *(via `secrets/backend.env`)* | Shared secret for `/internal/*` endpoints (or `INTERNAL_SERVICE_TOKEN_FILE`) |
| `INTERNAL_SERVICE_TOKEN_FILE` | `Path` | *(optional)* | *(unset)* | Fallback secret file path if `INTERNAL_SERVICE_TOKEN` is unset |
| `ALLOWED_ORIGINS` / `ALLOWED_ORIGIN` | `csv` | `https://localhost:4173,http://localhost:4173` | `https://localhost:4173,http://localhost:4173` | Explicit CORS frontend origins; wildcard `*` is rejected |
| `AUTH_RATE_LIMIT_REQUESTS` | `int` | `200` | `${AUTH_RATE_LIMIT_REQUESTS:-2000}` | Max auth requests per IP per bucket per window (`> 0`) |
| `AUTH_RATE_LIMIT_WINDOW_SECONDS` | `int` | `60` | `${AUTH_RATE_LIMIT_WINDOW_SECONDS:-60}` | Sliding rate-limit window duration in seconds (`> 0`) |
| `SESSION_CACHE_TTL_SECONDS` | `float` | `0.0` | `${SESSION_CACHE_TTL_SECONDS:-5.0}` | Active session cache TTL in seconds (`>= 0`, `0.0` disables cache) |
| `UPSTREAM_TIMEOUT_SECONDS` | `float` | `10.0` | `10.0` | Shared `httpx.AsyncClient` request timeout (`> 0`) |
| `MAX_REQUEST_BODY_BYTES` | `int` | `1048576` (1 MiB) | `1048576` | Default maximum incoming request body size (`> 0`) |
| `MAX_AVATAR_UPLOAD_BYTES` | `int` | `2621440` (2.5 MiB) | `2621440` | Maximum body size for `PUT /api/v1/player/avatar` (`> 0`) |
| `LOG_BUFFER_MAXLEN` | `int` | `1000` | `1000` | Maximum number of events retained in `AuditLogBuffer` (`> 0`) |

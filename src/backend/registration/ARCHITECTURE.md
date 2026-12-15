# Registration Microservice — Internal Architecture

> **Service:** `registration` (Monster Tamers — ASE 2026/2027, MESA Group)  
> **Runtime:** Python 3.12 · FastAPI (`0.165.1`) · Uvicorn (`uvloop` + `httptools`) · HTTPS `:8001` · Non-root container (`appuser`, UID/GID `10001`)  
> **Owned Data Stores:** Private SQLite database (`/app/db/registration.db`, WAL mode) and private Redis instance (`registration-redis:6379/0`)

---

## 1. Architectural Overview

The `registration` microservice is the authoritative identity vault for **Monster Tamers**. It owns account creation (`US-01`), password hashing, per-user envelope encryption of sensitive PII at rest, credential verification for the `login` service, username Bloom filter maintenance, and pull-based audit logging for the `logger` service.

In accordance with the project's acyclic dependency DAG:
- **Inbound callers:** `gateway` (`POST /register`), `login` (`POST /internal/verify-credentials`, `GET /internal/bloom-filter`), `logger` (`GET /internal/logs`), and Docker health probes (`GET /health`).
- **Outbound service dependencies:** **None** (leaf microservice; only communicates with its own private SQLite file and private `registration-redis` container).

![Registration Internal Architecture](./architecture.svg)

---

## 2. Internal Module Breakdown

All runtime code resides under `src/backend/registration/app/`:

| Module | Responsibility | Key Components |
| :--- | :--- | :--- |
| [`app/main.py`](./app/main.py) | ASGI application factory, lifespan bootstrap, HTTP security middleware, and uniform error serialization. | `create_app()`, `lifespan()`, `request_context_and_security_headers()`, `_sanitize_validation_errors()`, exception handlers for `401`/`403`/`409`/`422`/`500`. |
| [`app/config.py`](./app/config.py) | Fail-fast configuration and secret loading from environment variables or Docker secret `*_FILE` mounts. | `Settings` (frozen dataclass with `repr=False` on secrets), `load_settings()`, `get_settings()`. |
| [`app/routes.py`](./app/routes.py) | FastAPI `APIRouter` exposing public, internal, and health endpoints plus internal token authentication guard. | `register_account()`, `verify_user_credentials()`, `get_bloom_filter()`, `get_internal_logs()`, `healthcheck()`, `_require_internal_service_token()`. |
| [`app/schemas.py`](./app/schemas.py) | Strict Pydantic v2 request/response contracts (`extra="forbid"`, `str_strip_whitespace=True`). | `RegisterRequest/Response`, `VerifyCredentialsRequest/Response`, `BloomFilterResponse`, `InternalLogsResponse`, `AuditLogEvent`, `ErrorResponse`, `HealthResponse`. |
| [`app/service.py`](./app/service.py) | Application-layer orchestration coordinating crypto, storage, Python 3.12 `match/case` validation, and audit logging. | `RegistrationService`, `InvalidCredentialsError`. |
| [`app/security.py`](./app/security.py) | Cryptographic engine offloaded via `asyncio.to_thread`: OWASP Argon2id + pepper, PBKDF2-HMAC-SHA256 KEK, AES-256-GCM DEK/email envelope encryption, timing-safe anti-enumeration, and constant-time internal token check. | `prepare_registration_crypto()`, `verify_credentials()`, `derive_kek()`, `wrap_user_dek()`, `unwrap_user_dek()`, `encrypt_email()`, `decrypt_email()`, `warmup_dummy_crypto()`, `verify_internal_token()`. |
| [`app/repository.py`](./app/repository.py) | Async SQLite persistence (`aiosqlite`) and lock-coordinated Redis Bloom filter synchronization (`redis.asyncio`). | `RegistrationRepository`, `UsernameAlreadyExistsError`, `CreatedUserRecord`, `initialize()`, `create_user()`, `get_user_crypto_by_username()`, `get_bloom_snapshot()`, `rebuild_bloom_filter()`. |
| [`app/bloom.py`](./app/bloom.py) | Pure-Python MSB-first Bloom filter bitset matching Redis `SETBIT` semantics and deterministic SHA-256 hashing. | `BloomFilter`, `BloomFilterSnapshot`, `compute_bit_positions()`. |
| [`app/log_buffer.py`](./app/log_buffer.py) | Thread-safe in-memory audit ring buffer with recursive PII/secret metadata stripping and cursor pagination. | `AuditLogBuffer`, `_is_forbidden_key()`, `_sanitize_metadata()`. |

---

## 3. Startup Lifespan, Middleware & Hardening

### 3.1 Lifespan Bootstrap (`app/main.py`)
During FastAPI `lifespan` startup:
1. **Settings validation:** Loads and validates `Settings` via `load_settings()` (supports both direct environment variables and `*_FILE` mounted secrets; rejects secrets shorter than 8 characters, PBKDF2 iterations below `100,000`, invalid `REDIS_URL`, or missing TLS cert/key files when `REQUIRE_TLS_FILES=true`).
2. **Dummy crypto warmup:** Calls `warmup_dummy_crypto()` to precompute and cache (`@lru_cache(maxsize=1)`) the random dummy Argon2id hash and 16-byte KDF salt so the first missing-user login incurs zero extra initialization latency.
3. **Storage & Bloom sync:** Instantiates `AuditLogBuffer`, connects to `registration-redis` (`decode_responses=False`), creates `RegistrationRepository`, and runs `await active_repo.initialize()` — creating the `users` table if absent and rebuilding the Redis Bloom filter from SQLite so Redis is immediately consistent after cold boot or crash recovery.
4. **FastAPI telemetry workaround:** Instantiates `FastAPI(..., telemetry={"tracing": False, "metrics": False, "logs": False})` per project invariant to prevent the `fastapi==0.165.1` / `opentelemetry-api==1.46.0` incompatibility.

### 3.2 Request Context, Security Headers & Error Sanitization
- Every HTTP response passes through `request_context_and_security_headers` middleware, which resolves or generates a `X-Request-ID` (sanitizing newlines and capping length at 128 chars) and enforces:
  - `Strict-Transport-Security: max-age=31536000; includeSubDomains`
  - `X-Content-Type-Options: nosniff`
  - `X-Frame-Options: DENY`
  - `Cache-Control: no-store`
- **No secret echoing on `422`:** `_sanitize_validation_errors()` strips `input` values from Pydantic `RequestValidationError` entries using `match/case`, ensuring submitted passwords or emails are never reflected in error responses.
- **Opaque `500` responses:** Unhandled exceptions log only the exception class name and `request_id` (no stack trace or payload) and return a generic `INTERNAL_SERVER_ERROR` JSON envelope.
- **Internal endpoint authentication:** All `/internal/*` routes require `X-Internal-Service-Token`, verified in constant time via `hmac.compare_digest()` (`verify_internal_token`). Rejected calls emit an `INTERNAL_AUTH_REJECTED` warning event and return `403 INVALID_INTERNAL_TOKEN`.

---

## 4. Core End-to-End Flows

### 4.1 User Registration Flow (`POST /register`)

1. **Input validation (`schemas.py`):** `RegisterRequest` enforces `username` (`3..24` chars, `^[a-zA-Z0-9_]+$`), `password` (`8..128` chars), optional `email` (`EmailStr | None`), and forbids extra fields.
2. **UUID generation (`service.py`):** `RegistrationService.register_user()` assigns a new `user_id = str(uuid.uuid4())`.
3. **Off-loop cryptographic preparation (`security.py`):** Awaits `prepare_registration_crypto(...)`, which runs `prepare_registration_crypto_sync(...)` inside a worker thread via `asyncio.to_thread` so CPU/memory-intensive hashing does not block the Uvicorn event loop:
   - Computes OWASP Argon2id password hash with domain-separated pepper.
   - Generates a random 16-byte `kdf_salt`, derives the 256-bit `KEK` via PBKDF2-HMAC-SHA256, generates a fresh 256-bit `user_dek`, wraps `user_dek` with AES-256-GCM, and (if provided) encrypts `email` with `user_dek` under AES-256-GCM.
4. **Atomic SQLite insert (`repository.py`):** Inserts the `EncryptedUserArtifacts` row into `users` with a UTC ISO-8601 `created_at` timestamp. A duplicate username triggers `aiosqlite.IntegrityError` on the `UNIQUE` constraint, which maps to `UsernameAlreadyExistsError` (`409 USERNAME_ALREADY_EXISTS`) and logs `REGISTER_CONFLICT`.
5. **Bloom filter update (`repository.py`):** Under `self._bf_lock`, checks Redis `bf:bitset` byte length and `bf:meta` consistency. If healthy, executes a Redis `MULTI/EXEC` pipeline issuing `k=5` `SETBIT` commands on `bf:bitset` and `INCR bf:version`. If missing or drifted, triggers `_rebuild_bloom_unlocked()` from SQLite.
6. **Audit & response:** Records `USER_REGISTERED` (`INFO`, no PII) in `AuditLogBuffer` and returns `201 Created` with `{user_id, username, created_at}`.

### 4.2 Credential Verification Flow (`POST /internal/verify-credentials`)

1. **Token guard & schema check:** Validates `X-Internal-Service-Token` (`403` on failure) and `VerifyCredentialsRequest` (`username`, `password`).
2. **Repository lookup:** Fetches `StoredUserCrypto | None` by `username` from `registration.db`.
3. **Off-loop timing-safe verification (`security.py`):** Awaits `verify_credentials(...)` (`asyncio.to_thread` -> `verify_credentials_sync`):
   - **If user exists:** Verifies the Argon2id hash **and** always executes `derive_kek(...)` regardless of whether Argon2id matched. Only if `argon_ok` is `True` does it attempt `unwrap_user_dek(...)` with AES-256-GCM (verifying tag and `user_id` AAD). Any mismatch or `InvalidTag` returns `CredentialCheckResult(valid=False)`.
   - **If user does not exist:** Executes dummy Argon2id + dummy PBKDF2-HMAC-SHA256 work (Section 6) and returns `CredentialCheckResult(valid=False)`.
4. **Pattern-matched decision (`service.py`):** Matches the result dict with Python 3.12 `match/case`:
   - On success: logs `VERIFY_SUCCESS` and returns `200 OK` with `{valid: true, user_id, username}` (never exposing `user_dek`, `password_hash`, or `email`).
   - On failure: logs `VERIFY_FAILED` and raises `InvalidCredentialsError` (`401 INVALID_CREDENTIALS`, identical message whether the user exists or the password is wrong).

---

## 5. Cryptographic Architecture & Per-User Envelope Encryption

### 5.1 Password Hashing (Argon2id + Domain-Separated Pepper)
Before reaching Argon2id, the plaintext password is combined with the application-wide secret `PASSWORD_PEPPER` using HMAC-SHA256 with an explicit domain prefix:

```text
argon_input = HEX(HMAC-SHA256(key = PASSWORD_PEPPER, msg = b"argon2id:" || password))
password_hash = Argon2id(argon_input, memory_cost=19456 KiB, time_cost=2, parallelism=1, hash_len=32, salt_len=16)
```

- Parameters align with the **OWASP Password Storage Cheat Sheet** baseline (`19 MiB` RAM, `2` iterations, `1` lane, `Argon2id` variant `Type.ID`).
- Domain separation (`b"argon2id:"`) guarantees that the Argon2id input is cryptographically independent from the KEK derivation input even though both incorporate the same `PASSWORD_PEPPER`.

### 5.2 Per-User Envelope Encryption (DEK / KEK Hierarchy)

Sensitive user data (currently `email`, extensible to future PII fields) is encrypted at rest under a **per-user Data Encryption Key (`user_dek`)**, which is itself wrapped by a **password-derived Key Encryption Key (`KEK`)**:

```text
1. KEK Input (domain-separated):
   kek_input   = HMAC-SHA256(key = PASSWORD_PEPPER, msg = b"kek-v1:" || password)

2. KEK Derivation (per-user 16-byte CSPRNG salt):
   KEK (256b)  = PBKDF2-HMAC-SHA256(password = kek_input, salt = kdf_salt, iterations = 600_000)

3. DEK Generation & Authenticated Wrapping (12-byte CSPRNG nonce):
   user_dek    = AESGCM.generate_key(256 bits)
   wrapped_dek = AES-256-GCM.Encrypt(key = KEK, nonce = dek_nonce,
                                     plaintext = user_dek,
                                     aad = b"registration:dek:" || user_id)

4. PII Encryption (12-byte CSPRNG nonce, if email is provided):
   email_ct    = AES-256-GCM.Encrypt(key = user_dek, nonce = email_nonce,
                                     plaintext = email.encode("utf-8"),
                                     aad = b"registration:email:" || user_id)
```

**Security properties achieved:**
- **Row-swapping prevention (AAD binding):** Both `wrapped_dek` and `email_ct` bind the authenticated encryption tag to `user_id` via distinct AAD namespaces (`registration:dek:{user_id}` and `registration:email:{user_id}`). Copying an encrypted column from one user row to another causes AES-GCM `InvalidTag` failure.
- **Defense-in-depth at rest:** Compromising `registration.db` alone yields neither plaintext emails nor crackable keys without both the user's password and the out-of-band `PASSWORD_PEPPER`.
- **Key isolation & clean rotation:** Every user has a unique 256-bit `user_dek`; rotating a user's password only requires re-wrapping `user_dek` with a new KEK without re-encrypting all user PII.
- **No secret leakage in memory reprs:** `Settings.password_pepper`, `Settings.internal_service_token`, and `CredentialCheckResult.user_dek` are marked `field(repr=False)`.

---

## 6. Constant-Time Dummy Work (Anti-Enumeration Defense)

To mitigate **username enumeration via response-time side channels** during `POST /internal/verify-credentials`:

| Execution Path | Argon2id Work | PBKDF2-HMAC-SHA256 Work | AES-GCM Unwrap | HTTP Result |
| :--- | :--- | :--- | :--- | :--- |
| **User not found** (`record is None`) | `verify_password_hash(dummy_hash, password, pepper)` | `derive_kek(password, pepper, dummy_salt, 600k)` | Skipped (sub-microsecond) | `401 INVALID_CREDENTIALS` |
| **User exists, wrong password** | `verify_password_hash(stored.password_hash, ...)` | `derive_kek(password, pepper, stored.kdf_salt, 600k)` | Skipped | `401 INVALID_CREDENTIALS` |
| **User exists, valid password** | `verify_password_hash(stored.password_hash, ...)` | `derive_kek(password, pepper, stored.kdf_salt, 600k)` | `unwrap_user_dek(...)` | `200 OK` |

- `dummy_hash` and `dummy_salt` are generated once at startup by `warmup_dummy_crypto()` using `os.urandom(32)` and `os.urandom(16)`, cached in process memory.
- Both failure paths execute the exact same heavy cryptographic work (~Argon2id + 600,000 PBKDF2 iterations) and return the exact same `401` payload (`"Invalid username or password."`), eliminating timing discrepancies between unknown usernames and wrong passwords.

---

## 7. Bloom Filter Synchronization (`bloom.py` & `repository.py`)

The `login` microservice uses a local copy of the username Bloom filter (fetched via `GET /internal/bloom-filter`) to reject clearly non-existent usernames quickly before calling `POST /internal/verify-credentials`.

### 7.1 Bitset & Hashing Specification
- **Default dimensions:** `bit_size = 8192` bits (`1,024` bytes), `hash_count = 5`, `salt = "mesa-registration-bf-v1"`.
- **Deterministic bit positions (`compute_bit_positions`):**
  ```text
  for idx in 0 .. hash_count - 1:
      digest = SHA-256(f"{salt}:{idx}:{username}".encode("utf-8"))
      pos[idx] = int.from_bytes(digest[:8], "big") % bit_size
  ```
- **Redis `SETBIT` bit-ordering compatibility:** `BloomFilter._bit_coords(bit_pos)` maps `bit_pos` to `(byte_index = bit_pos // 8, mask = 1 << (7 - (bit_pos % 8)))`, matching Redis's **MSB-first (big-endian bit)** layout byte-for-byte. This allows `registration` to mutate individual bits directly in Redis via `SETBIT` while `BloomFilter.from_snapshot()` decodes the exact same bytes on the consumer side.

### 7.2 Redis Data Model & Concurrency
`registration-redis` stores three keys coordinated under an in-process `asyncio.Lock` (`_bf_lock`):

| Redis Key | Type / Format | Purpose |
| :--- | :--- | :--- |
| `bf:bitset` | Binary string (`1,024` bytes) | Raw MSB-first bit array updated via `SETBIT` or full `SET`. |
| `bf:version` | ASCII integer string | Monotonically incremented on every user insertion (`INCR`) or rebuild. |
| `bf:meta` | UTF-8 JSON object | `{"bit_size": 8192, "hash_count": 5, "salt": "..."}` used to detect parameter drift. |

### 7.3 Self-Healing Synchronization
- **On startup (`initialize()`):** Always calls `rebuild_bloom_filter()`, loading all usernames from SQLite (`SELECT username FROM users ORDER BY rowid ASC`), populating a fresh `BloomFilter`, incrementing `bf:version`, and writing all three keys atomically via a Redis `MULTI/EXEC` pipeline.
- **On user registration (`create_user()`):** After SQLite commit, verifies `STRLEN bf:bitset == bit_size // 8` and `bf:meta` matches current `Settings`. If consistent, runs `MULTI/EXEC` with `5 × SETBIT` + `INCR bf:version`; otherwise transparently triggers `_rebuild_bloom_unlocked()`.
- **On snapshot read (`get_bloom_snapshot()`):** Executes `MGET bf:bitset bf:version bf:meta` and validates length, version (`>= 1`), and metadata via `match/case`. If Redis was flushed, restarted without data, or configured with different parameters, it automatically rebuilds from SQLite and returns the freshly synchronized `BloomFilterSnapshot` (with Base64-encoded `bitset_b64`).

---

## 8. SQLite Schema & Storage Configuration

`registration.db` is accessed asynchronously via `aiosqlite` with per-connection PRAGMAs configured in `RegistrationRepository._connect_db()`:

```sql
PRAGMA journal_mode = WAL;      -- Concurrent readers + non-blocking writes
PRAGMA synchronous  = NORMAL;   -- Crash-safe performance balance under WAL
PRAGMA foreign_keys = ON;       -- Enforce referential integrity
PRAGMA busy_timeout = 5000;     -- 5s retry window on transient write contention
```

### `users` Table DDL

```sql
CREATE TABLE IF NOT EXISTS users (
    user_id       TEXT PRIMARY KEY,       -- UUIDv4 string
    username      TEXT NOT NULL UNIQUE,   -- Unique player handle (3..24 [a-zA-Z0-9_])
    password_hash TEXT NOT NULL,          -- PHC-formatted OWASP Argon2id hash (of peppered HMAC)
    kdf_salt      BLOB NOT NULL,          -- 16-byte CSPRNG salt for PBKDF2-HMAC-SHA256 KEK
    wrapped_dek   BLOB NOT NULL,          -- AES-256-GCM ciphertext + 16B tag of 32B user_dek (48B)
    dek_nonce     BLOB NOT NULL,          -- 12-byte CSPRNG AES-GCM nonce for wrapped_dek
    email_ct      BLOB,                   -- Optional AES-256-GCM ciphertext + 16B tag of UTF-8 email
    email_nonce   BLOB,                   -- Optional 12-byte CSPRNG AES-GCM nonce for email_ct
    created_at    TEXT NOT NULL           -- UTC ISO-8601 timestamp (e.g. 2026-12-14T17:30:00.123456Z)
);
```

---

## 9. Pull-Based Audit Logging (`log_buffer.py`)

Consistent with the project's **periodic pull** observability architecture (`logger -> registration`), `registration` never pushes logs over the network. Instead, it maintains an in-memory `AuditLogBuffer` queried by `logger` via `GET /internal/logs?since_id=<cursor>&limit=<n>`.

### 9.1 Buffer Mechanics
- **Data structure:** Bounded `collections.deque(maxlen=1000)` (configurable via `LOG_BUFFER_MAXLEN >= 10`) guarded by a `threading.Lock`.
- **Cursor pagination:** Each event receives a monotonically increasing `event_id` (`>= 1`) and UTC ISO-8601 `timestamp`. `read_since(since_id, limit)` (with `1 <= limit <= 500`, default `200`) returns deep-copied events where `event_id > since_id` and `next_cursor = batch[-1]["event_id"]` (or `max(since_id, _last_id)` when caught up).

### 9.2 Recursive Zero-PII Metadata Sanitizer
Before storing any event, `_sanitize_metadata()` recursively deep-copies `metadata` (capping nesting at `MAX_METADATA_DEPTH = 8` with `"[TRUNCATED]"`) and drops any key whose normalized tokens or compound names match sensitive identifiers — handling `camelCase`, `snake_case`, and punctuation boundaries:
- **Forbidden words:** `password`, `passwd`, `pwd`, `email`, `dek`, `kek`, `pepper`, `token`, `authorization`, `secret`, `credential`, `credentials`, `jwt`, `apikey`.
- **Forbidden compounds:** `user_dek`, `wrapped_dek`, `kdf_salt`, `password_pepper`, `password_hash`, `access_token`, `refresh_token`, `internal_service_token`, `x_internal_service_token`, `api_key`, `private_key`, `master_key`.

### 9.3 Emitted Audit Event Catalog

| `event_type` | Level | Trigger | Recorded Metadata |
| :--- | :--- | :--- | :--- |
| `USER_REGISTERED` | `INFO` | Successful `POST /register` | `user_id`, `request_id`, `{"username": ...}` |
| `REGISTER_CONFLICT` | `WARNING` | Duplicate username (`409`) | `request_id`, `{"username": ..., "reason": "duplicate_username"}` |
| `VERIFY_SUCCESS` | `INFO` | Valid credentials + DEK unwrap | `user_id`, `request_id`, `{"username": ...}` |
| `VERIFY_FAILED` | `WARNING` | Unknown user, wrong password, or DEK unwrap failure | `request_id`, `{"username": ..., "reason": "invalid_credentials"}` |
| `BF_SNAPSHOT_SERVED` | `INFO` | `GET /internal/bloom-filter` served | `request_id`, `{"bf_version": ..., "bit_size": ..., "hash_count": ...}` |
| `INTERNAL_AUTH_REJECTED` | `WARNING` | Missing or invalid `X-Internal-Service-Token` | `request_id`, `{"path": ...}` |

---

## 10. Configuration Reference (`config.py`)

| Variable | File Override | Default | Validation / Notes |
| :--- | :--- | :--- | :--- |
| `PASSWORD_PEPPER` | `PASSWORD_PEPPER_FILE` | *(required)* | Min 8 chars; hidden from `repr`. |
| `INTERNAL_SERVICE_TOKEN` | `INTERNAL_SERVICE_TOKEN_FILE` | *(required)* | Min 8 chars; hidden from `repr`. |
| `SQLITE_PATH` | — | `/app/db/registration.db` | Must not point to a directory. |
| `REDIS_URL` | — | `redis://registration-redis:6379/0` | Must use `redis://` or `rediss://` with hostname. |
| `TLS_CERT_PATH` | — | `/app/secrets/registration.crt` | Verified as existing file when `REQUIRE_TLS_FILES=true`. |
| `TLS_KEY_PATH` | — | `/app/secrets/registration.key` | Verified as existing file when `REQUIRE_TLS_FILES=true`. |
| `REQUIRE_TLS_FILES` | — | `true` | Boolean flag (`1/true/yes/on` vs `0/false/no/off`). |
| `BF_BIT_SIZE` | — | `8192` | Positive multiple of 8. |
| `BF_HASH_COUNT` | — | `5` | Positive integer. |
| `BF_SALT` | `BF_SALT_FILE` | `mesa-registration-bf-v1` | Non-empty string. |
| `PBKDF2_ITERATIONS` | — | `600000` | Must be `>= 100000`. |
| `LOG_BUFFER_MAXLEN` | — | `1000` | Must be `>= 10`. |

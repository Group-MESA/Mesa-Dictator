# TODO — Registration Service (`src/backend/registration`)

**Owner**: Simone Infantino  
**Internal HTTPS Port**: `8001`  
**Dedicated Datastores**: `SQLite` (`db/registration.db`) + `Redis` (`registration-redis:6379`)  
**References**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/registration.yaml](../../../docs/openapi/registration.yaml)

---

## 1. Infrastructure Setup & Dependencies
- [x] Create `requirements.txt` with pinned versions from [requirements-common.txt](../../../requirements-common.txt) (`fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `email-validator==2.4.0`, `argon2-cffi==25.1.0`, `cryptography==51.0.0`, `aiosqlite==0.22.1`, `redis==8.2.0`).
- [x] Write `Dockerfile` (`python:3.12.8-slim`, non-root user `appuser` UID `10001`) with Uvicorn TLS startup on port `8001`.
- [x] Create `app/config.py`: load `SQLITE_PATH`, `REDIS_URL`, `PASSWORD_PEPPER`, `INTERNAL_SERVICE_TOKEN`, `TLS_CERT_PATH`, `TLS_KEY_PATH`.

## 2. Security, Hashing & Per-User Envelope Encryption (`app/security.py`)
- [x] **Password Hashing (`Argon2id + Pepper`)**: combine `password + PEPPER` (or HMAC pre-hash) and hash with `argon2.PasswordHasher`.
- [x] **Database Encryption tied to user password (Envelope Encryption)**:
  - On registration, generate a `kdf_salt` (16 random bytes) and a `user_dek` (32 random AES-256 bytes).
  - Derive the **KEK** from the user's password via `PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=kdf_salt, iterations=600_000)`.
  - Encrypt (*wrap*) `user_dek` with `AESGCM(kek)` and store `(wrapped_dek, dek_nonce, kdf_salt)` in the `users` table.
  - Use `AESGCM(user_dek)` to encrypt sensitive user data (`email_ct`, `email_nonce`, any PII metadata) before writing to `registration.db`.
  - During login verification (`verify-credentials`), verify Argon2id and test unwrapping `user_dek` with the provided password.
- [x] Verify `X-Internal-Service-Token` using `hmac.compare_digest` on all `/internal/*` endpoints.

## 3. Bloom Filter & Repository (`app/bloom.py`, `app/repository.py`)
- [x] Implement a deterministic Bloom Filter (e.g., `bit_size=8192`, `hash_count=5`, `hashlib.sha256` with salt) serializable into `bitset_b64` + incremental `version`.
- [x] On startup (`lifespan`), initialize the `users` table in `registration.db` (using **parameterized queries only** `?`) and rebuild the Bloom Filter in `registration-redis` by loading all existing `username`s.
- [x] On every successful new registration, add `username` to the Bloom Filter and atomically increment `bf_version`.

## 4. Log Buffer for `logger` Pull (`app/log_buffer.py`)
- [x] Implement a local event ring buffer (`USER_REGISTERED`, `REGISTER_CONFLICT`, `VERIFY_SUCCESS`, `VERIFY_FAILED`, `BF_SNAPSHOT_SERVED`) without ever including passwords, `email`, `user_dek`, or `PEPPER`.
- [x] Expose `GET /internal/logs?since_id=0&limit=200` protected by `X-Internal-Service-Token`.

## 5. Business Logic & REST Endpoints (`app/schemas.py`, `app/service.py`, `app/routes.py`)
- [x] Pydantic models with `extra="forbid"`, `username` regex `^[a-zA-Z0-9_]{3,24}$`, `password` min 8 chars, `EmailStr | None`.
- [x] Use `match ... case` to handle response/error states on dicts and JSON payloads.
- [x] Implement endpoints:
  - `GET /health` $\rightarrow$ `200 OK`
  - `POST /register` $\rightarrow$ `201 Created` (`user_id` UUID, `username`, `created_at`), `409 Conflict` if `username` already exists, `422` if input is invalid.
  - `GET /internal/bloom-filter` (`X-Internal-Service-Token`) $\rightarrow$ `200 OK` with `{version, bit_size, hash_count, salt, bitset_b64}`.
  - `POST /internal/verify-credentials` (`X-Internal-Service-Token`) $\rightarrow$ `200 OK` `{valid: true, user_id, username}` or `401 Unauthorized` (performing a dummy Argon2 verify if user is absent to prevent timing attacks).
  - `GET /internal/logs` (`X-Internal-Service-Token`).

## 6. Verification & Testing
- [x] Unit tests in `src/backend/registration/tests/unit/`: Argon2id+pepper, `user_dek` unwrap with correct vs wrong password, `email` encryption/decryption, zero Bloom Filter false negatives.
- [x] Bruno component tests in `src/backend/registration/tests/component/`: at least one `2xx` and one `4xx` for `/register`, `/internal/bloom-filter`, `/internal/verify-credentials`, `/internal/logs`.
- [x] Export OpenAPI and verify with `./scripts/run_tests.sh service registration` and `./scripts/run_tests.sh security registration`.

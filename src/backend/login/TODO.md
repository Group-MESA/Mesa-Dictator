# TODO — Login Service (`src/backend/login`)

**Owner**: Simone Infantino  
**Internal HTTPS Port**: `8002`  
**Dedicated Datastore**: `Redis` (`login-redis:6379`)  
**References**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/login.yaml](../../../docs/openapi/login.yaml)

---

## 1. Infrastructure Setup & Dependencies
- [x] Create `requirements.txt` with pinned versions from [requirements-common.txt](../../../requirements-common.txt) (`fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `httpx==0.29.0`, `PyJWT[crypto]==2.15.1`, `cryptography==51.0.0`, `redis==8.2.0`, `python-multipart==0.0.34`).
- [x] Write `Dockerfile` (`python:3.12.8-slim`, `USER appuser` UID `10001`) with Uvicorn HTTPS startup on port `8002`.
- [x] Create `app/config.py`: load `REDIS_URL`, `REGISTRATION_URL` (`https://registration:8001`), `CA_CERT_PATH`, `JWT_PRIVATE_KEY_PATH`, `JWT_PUBLIC_KEY_PATH`, `JWT_TTL_SECONDS` (`1800`), `INTERNAL_SERVICE_TOKEN`.

## 2. Bloom Filter Cache & Credential Verification (`app/bloom_client.py`, `app/service.py`)
- [x] On startup (and when the cache in `login-redis` exceeds `BF_TTL_SECONDS=5`), fetch the snapshot from `GET https://registration:8001/internal/bloom-filter` with `X-Internal-Service-Token` and store it in `login-redis` (`bf:snapshot`).
- [x] During `POST /token`:
  1. Check `username` locally against the cached Bloom Filter (fast refresh if absent and stale > 5s to avoid false negatives on newly registered users).
  2. If the Bloom Filter returns **absent** $\rightarrow$ immediately respond `401 Unauthorized` (`INVALID_CREDENTIALS`) **without** calling `registration`.
  3. If the Bloom Filter returns **possibly present** $\rightarrow$ call `POST https://registration:8001/internal/verify-credentials` over verified `httpx` HTTPS and handle the JSON response with `match ... case`.

## 3. `RS256` JWT Issuance, Redis Sessions & JWKS (`app/security.py`, `app/repository.py`)
- [x] Sign `RS256` JWT with `jwt_private.pem` containing:
  - `sub` (`user_id`), `username`, `jti` (UUIDv4), `iat`, `exp` (`now + 1800s`), `token_type: "access"`.
- [x] Save key `session:{jti}` in `login-redis` with TTL = `expires_in` (e.g., JSON `{user_id, username, active: true}`).
- [x] On `POST /logout`: verify JWT, set `revoked:{jti}` in `login-redis` (with remaining TTL until `exp`), and delete `session:{jti}` (**US-05**).
- [x] Build and serve `GET /.well-known/jwks.json` extracting `n` and `e` (Base64URL) from `jwt_public.pem`.

## 4. Log Buffer for `logger` Pull (`app/log_buffer.py`)
- [x] Record events (`LOGIN_SUCCESS`, `LOGIN_BF_MISS`, `LOGIN_FAILED_CREDENTIALS`, `LOGOUT`, `BF_REFRESHED`) in the local ring buffer (never store passwords or full JWTs!).
- [x] Expose `GET /internal/logs?since_id=0&limit=200` protected by `X-Internal-Service-Token`.

## 5. REST Endpoints (`app/routes.py`, `app/main.py`)
- [x] `GET /health` $\rightarrow$ `200 OK`
- [x] `POST /token`: accepts `application/x-www-form-urlencoded` (OAuth2 Password Grant: `username`, `password`, optional `grant_type` `"password"`), returns `{"access_token", "token_type": "bearer", "expires_in": 1800}` | `401` | `422`.
- [x] `POST /logout` (Bearer JWT) $\rightarrow$ `200 OK` | `401` (if already revoked/expired).
- [x] `GET /session` (Bearer JWT) $\rightarrow$ `200 OK` `{user_id, username, jti, expires_at}` | `401`.
- [x] `GET /.well-known/jwks.json` $\rightarrow$ `200 OK`.
- [x] `GET /internal/sessions/{jti}` (`X-Internal-Service-Token`) $\rightarrow$ `200 OK` `{"jti", "active", "revoked"}` | `403`.
- [x] `GET /internal/logs` (`X-Internal-Service-Token`).

## 6. Verification & Testing
- [x] Unit tests in `src/backend/login/tests/unit/`: `RS256` JWT signing/verification, Redis revocation, `registration` response handling with `match ... case`, BF miss shortcut.
- [x] Bruno component tests in `src/backend/login/tests/component/`: `2xx` and `4xx` on `/token`, `/logout`, `/session`, `/internal/sessions/{jti}`, `/internal/logs` (using `registration` mock/stub for isolated testing, documented in README).
- [x] Run `./scripts/run_tests.sh service login` and `./scripts/run_tests.sh security login`.

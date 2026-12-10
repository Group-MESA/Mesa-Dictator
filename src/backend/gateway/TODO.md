# TODO — API Gateway (`src/backend/gateway`)

**Owner**: Antonio Tamborrino  
**Exposed HTTPS Port**: `8443` (`https://localhost:8443`)  
**Datastore**: None (stateless)  
**References**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/gateway.yaml](../../../docs/openapi/gateway.yaml)

---

## 1. Infrastructure & Dependencies Setup
- [x] Copy [requirements-common.txt](../../../requirements-common.txt) into `requirements.txt` (only pinned `==` versions: `fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `httpx==0.29.0`, `PyJWT[crypto]==2.15.1`, `cryptography==51.0.0`, `python-multipart==0.0.34`).
- [x] Write `Dockerfile` based on `python:3.12.8-slim` with non-root user `appuser` (`UID 10001`) starting Uvicorn over HTTPS (`--ssl-certfile secrets/gateway.crt --ssl-keyfile secrets/gateway.key --port 8443`, relative to `WORKDIR`).
- [x] Create `app/config.py`: load HTTPS URLs of the 4 target services (`registration:8001`, `login:8002`, `cards_team:8003`, `duels:8004`), `CA_CERT_PATH`, `JWT_PUBLIC_KEY_PATH`, `INTERNAL_SERVICE_TOKEN`, `ALLOWED_ORIGIN` (`https://localhost:4173`, `http://localhost:4173`), failing immediately if any are missing.

## 2. Security, JWT & Rate Limiting (`app/security.py`, `app/middleware.py`)
- [x] Implement local `RS256` JWT verification with `PyJWT` and `jwt_public.pem` (signature check, `exp`, `token_type == "access"`, extracting `sub` and `jti`).
- [x] For protected routes, check session revocation on `login` via `httpx.AsyncClient(verify=CA_CERT_PATH)` to `GET https://login:8002/internal/sessions/{jti}` with `X-Internal-Service-Token` header. If expired, invalid, or revoked $\rightarrow$ `401 Unauthorized` (uniform error format from `GUIDELINE.md`).
- [x] Implement `X-Request-ID` middleware (generate UUID if missing) and security headers (`Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`).
- [x] Implement CORS restricted to the standalone frontend origin only.
- [x] Implement in-memory sliding-window per-IP rate limiter on `/api/v1/auth/register` and `/api/v1/auth/token` routes (e.g., max 20 req/min $\rightarrow$ `429 Too Many Requests`).

## 3. Log Buffer for `logger` Pull (`app/log_buffer.py`)
- [x] Implement an in-memory async ring buffer (e.g., `collections.deque(maxlen=1000)`) with incremental `event_id` and UTC timestamp.
- [x] Record structured routing/security events (e.g., `GATEWAY_AUTH_REJECTED`, `GATEWAY_RATE_LIMITED`, `GATEWAY_UPSTREAM_ERROR`), without ever storing passwords or `Bearer` tokens.
- [x] Expose `GET /internal/logs?since_id=0&limit=200` protected by `X-Internal-Service-Token` (used by `logger` polling).

## 4. Routing & Proxy (`app/routes.py`, `app/main.py`)
- [x] Expose `GET /health` $\rightarrow$ `{"status": "ok", "service": "gateway"}`.
- [x] Implement proxy dispatch via `match ... case` on configured paths/routes toward:
  - `registration`: `POST /api/v1/auth/register` $\rightarrow$ `/register`
  - `login`: `POST /api/v1/auth/token` (form-urlencoded), `POST /api/v1/auth/logout`, `GET /api/v1/auth/session`
  - `cards_team`: `/api/v1/player/*`, `/api/v1/cards*` (including binary streaming `GET /cards/{card_id}/image` and `multipart/form-data` `PUT /player/avatar`), `/api/v1/collection`, `/api/v1/team*`
  - `duels`: `/api/v1/encounters`, `/api/v1/duels*`
- [x] Forward `Authorization`, `X-Request-ID`, and handle upstream timeouts/errors (`httpx.RequestError` $\rightarrow$ `502 Bad Gateway` in the uniform JSON format).
- [x] **Do not** expose routes to `logger` (keeps the DAG acyclic!).

## 5. Verification & Testing
- [x] Write unit tests in `src/backend/gateway/tests/unit/` (rate limiter, valid/expired/revoked JWT verification, error mapping with `match ... case`, `X-Request-ID`).
- [ ] Collaborate with the team to complete `tests/integration/bruno/` and `tests/system/locust/locustfile.py` targeting only `https://localhost:8443`.
- [x] Run `./scripts/run_tests.sh unit gateway` and `./scripts/run_tests.sh security gateway`.

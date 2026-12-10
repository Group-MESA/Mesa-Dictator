# TODO — Logger Service (`src/backend/logger`)

**Owner**: Mario Stabile *(also owner of Infrastructure, Secrets & `compose.yaml` in the [general TODO](../../../TODO.md))*  
**Internal HTTPS Port**: `8005`  
**Dedicated Datastore**: `MongoDB` (`logger-mongo:27017`, database `mesa_logs`, collections `events` and `poll_cursors`)  
**References**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/logger.yaml](../../../docs/openapi/logger.yaml)

---

## 1. Infrastructure Setup & Dependencies
- [x] Create `requirements.txt` with pinned versions from [requirements-common.txt](../../../requirements-common.txt) (`fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `httpx==0.29.0`, `PyJWT[crypto]==2.15.1`, `pymongo==4.20.2`, `motor==3.7.1`).
- [x] Write `Dockerfile` (`python:3.12.8-slim`, `USER appuser` UID `10001`) with Uvicorn HTTPS on port `8005`.
- [x] Create `app/config.py`: `MONGO_URI` (with non-root MongoDB credentials), `MONGO_DB` (`mesa_logs`), `POLL_INTERVAL_SECONDS` (`5`), `POLL_TARGETS` (`gateway:8443`, `registration:8001`, `login:8002`, `cards_team:8003`, `duels:8004`), `CA_CERT_PATH`, `JWT_PUBLIC_KEY_PATH`, `INTERNAL_SERVICE_TOKEN`.

## 2. Periodic Pull Scheduler (`app/poller.py`)
- [x] On startup (`lifespan`), launch a background `asyncio.Task` that every `POLL_INTERVAL_SECONDS` (5s) queries all configured targets in parallel:
  - `GET https://<service>:<port>/internal/logs?since_id=<last_cursor>&limit=200` with `X-Internal-Service-Token` header.
  - Verify TLS via `CA_CERT_PATH`.
  - Handle resilience: if a single service is temporarily offline/timed out (`httpx.RequestError`), log the error locally and continue with the other services without crashing `logger`.
- [x] Use **`match ... case`** to parse the received payload (`case {"next_cursor": int(next_c), "events": list(events)}: ...`) and normalize each event.
- [x] Update the per-service cursor in the MongoDB `poll_cursors` collection only after events are successfully saved (idempotency via unique index `(service, event_id)`!).

## 3. Sanitization & MongoDB Persistence (`app/sanitizer.py`, `app/repository.py`)
- [x] Implement recursive sanitization with `match ... case` on event metadata to mask (`"***"`) any sensitive keys (`password`, `token`, `access_token`, `authorization`, `secret`, `dek`, `kek`, `wrapped_dek`, `pepper`).
- [x] Create MongoDB indexes on startup:
  - Compound unique index `(service, event_id)` on `events` (prevents duplicates if a cycle repeats).
  - Indexes on `user_id`, `timestamp`, `event_type`.

## 4. Security & REST Endpoints (`app/security.py`, `app/routes.py`)
- [x] `GET /health` $\rightarrow$ `200 OK` with MongoDB connection status and timestamp of the last successful pull per service.
- [x] `GET /logs` (Bearer JWT or `X-Internal-Service-Token`):
  - Query params validated with Pydantic (`service`, `event_type`, `limit` 1..100).
  - If called with Bearer JWT: **mandatorily** filter by `user_id == claims["sub"]` (zero access to other users' logs!).
  - If called with `X-Internal-Service-Token`: allows queries even without user filter (for audit/testing).
- [x] `POST /logs/poll-now` (`X-Internal-Service-Token`): immediately runs a full polling cycle and returns `{"polled_services": ..., "ingested": ...}` (essential for deterministic Bruno tests!).

## 5. Verification & Testing
- [x] Unit tests in `src/backend/logger/tests/unit/`: recursive sanitization with `match ... case`, cursor advancement, offline target handling during pull.
- [ ] Bruno component tests in `src/backend/logger/tests/component/`: `2xx` and `4xx` for `/health`, `/logs`, `/logs/poll-now` (collection and `stub_target.py` created; live execution against MongoDB + local TLS certificates remains).
- [x] Run `./scripts/run_tests.sh unit logger` and `./scripts/run_tests.sh security logger`.

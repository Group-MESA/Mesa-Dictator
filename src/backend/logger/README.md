# Logger Service (`src/backend/logger`)

**Owner**: Mario Stabile *(also owner of Infrastructure, Secrets & `compose.yaml`)*  
**Internal HTTPS Port**: `8005`  
**Dedicated Datastore**: MongoDB (`mesa_logs`, collections `events` and `poll_cursors`)  
**References**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/logger.yaml](../../../docs/openapi/logger.yaml) · [TODO.md](./TODO.md)

---

## 1. Architecture & Module Structure

The service adopts a **pull-based** architecture to preserve the acyclic DAG of the backend: none of the other microservices push to `logger`, nor does `gateway` expose a proxy to `logger`.

```text
src/backend/logger/
├── Dockerfile                # python:3.12.8-slim, USER appuser (UID/GID 10001), HTTPS :8005
├── requirements.txt          # Pinned == versions from requirements-common.txt
├── README.md
├── TODO.md
├── db/
│   ├── README.md             # Non-root MongoDB user bootstrap documentation
│   └── init-logger-user.sh   # /docker-entrypoint-initdb.d/ script for readWrite user on mesa_logs
└── app/
    ├── __init__.py
    ├── config.py             # Fail-fast env loading and POLL_TARGETS parsing via match/case
    ├── schemas.py            # Pydantic v2 models (extra="forbid", ErrorResponse, LogEvent, HealthResponse)
    ├── sanitizer.py          # Recursive sensitive key sanitization, Bearer/JWT redaction, MongoDB keys
    ├── security.py           # X-Internal-Service-Token (hmac.compare_digest) and JWT RS256 verification
    ├── repository.py         # LogRepositoryProtocol + MongoLogRepository (Motor, idempotent bulk upsert)
    ├── poller.py             # Periodic async HTTPS scheduler with asyncio.Lock and per-target resilience
    ├── routes.py             # REST endpoints: GET /health, GET /logs, POST /logs/poll-now
    └── main.py               # create_app factory, lifespan, X-Request-ID/security headers middleware, error handler
```

---

## 2. Configuration (Environment Variables)

Loaded in `app/config.py` inside the FastAPI `lifespan` (fail-fast if missing or malformed):

| Variable | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `MONGO_URI` | Yes | — | MongoDB connection URI with non-root credentials. |
| `CA_CERT_PATH` | Yes | — | Path to the CA certificate used to verify TLS toward targets. |
| `JWT_PUBLIC_KEY_PATH` | Yes | — | Path to the `RS256` public key (`jwt_public.pem`). |
| `INTERNAL_SERVICE_TOKEN` | Yes | — | Shared token to authenticate `X-Internal-Service-Token`. |
| `TLS_CERT_PATH` | Container | `/app/secrets/logger.crt` | Server TLS certificate passed to Uvicorn in the `Dockerfile`. |
| `TLS_KEY_PATH` | Container | `/app/secrets/logger.key` | TLS private key passed to Uvicorn in the `Dockerfile`. |
| `MONGO_DB` | No | `mesa_logs` | MongoDB database name. |
| `POLL_INTERVAL_SECONDS` | No | `5.0` | Periodic polling interval (`> 0`). |
| `POLL_BATCH_LIMIT` | No | `200` | `limit` parameter sent to targets (`1..500`). |
| `POLL_TIMEOUT_SECONDS` | No | `3.0` | Per-target HTTP timeout (`> 0`). |
| `POLL_TARGETS` | No | 5 canonical HTTPS targets | JSON object or CSV list `service=https://host:port`. |
| `ENABLE_BACKGROUND_POLLER` | No | `true` | Enables/disables the automatic startup loop. |

---

## 3. Expected Event Contract from `GET /internal/logs`

The `LogPoller` queries `GET https://<target>/internal/logs?since_id=<cursor>&limit=<batch_limit>` with the `X-Internal-Service-Token` header and expects JSON:

```json
{
  "next_cursor": 42,
  "events": [
    {
      "event_id": 42,
      "timestamp": "2026-12-04T12:00:00Z",
      "event_type": "USER_LOGIN",
      "level": "INFO",
      "user_id": "11111111-1111-1111-1111-111111111111",
      "request_id": "req-uuid",
      "message": "Login succeeded",
      "metadata": { "ip": "127.0.0.1" }
    }
  ]
}
```

- **Required fields per event**: `event_id` (`int >= 0`, booleans rejected), `timestamp` (ISO-8601), `event_type` (non-empty `str`).
- **Optional fields**: `level` (default `"INFO"`), `user_id`, `request_id`, `message`, `metadata` (any extra keys are sanitized and placed into `metadata`).
- **Security**: the `service` field is always enforced from the configured target name (never from the received payload); sensitive keys (`password`, `token`, `access_token`, `authorization`, `secret`, `dek`, `kek`, `wrapped_dek`, `pepper`, etc.) are masked with `"***"`, `Bearer`/JWT tokens in text are redacted, and `$`/`.` keys are neutralized before saving to MongoDB.

---

## 4. Local Verification & Component Tests

```bash
# Python unit tests (isolated in src/backend/logger/tests/unit)
./scripts/run_tests.sh unit logger -v

# Bandit static analysis and dependency audit
uv run --with bandit==1.9.4 bandit -r src/backend/logger/app -ll -ii
uv run --with pip-audit==2.10.1 pip-audit -r src/backend/logger/requirements.txt

# Isolated Docker image build (non-root appuser)
docker build -t mesa-logger-dev ./src/backend/logger
docker inspect --format '{{.Config.User}}' mesa-logger-dev
```

To run Bruno component tests in isolation with the HTTPS stub, see [tests/component/README.md](./tests/component/README.md).

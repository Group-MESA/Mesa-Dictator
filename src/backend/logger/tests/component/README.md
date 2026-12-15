# Bruno Component Tests — Logger Service (`src/backend/logger/tests/component`)

Isolated component test suite for the **`logger`** service (`https://localhost:8005`) with `2xx` and `4xx` coverage across all endpoints declared in [docs/openapi/logger.yaml](../../../../../docs/openapi/logger.yaml).

---

## 1. Suite Files

- [bruno.json](./bruno.json) — Bruno collection metadata.
- [environments/local.bru](./environments/local.bru) — Environment variables (`base_url`, `access_token`, `internal_token`, `jwt_sub`), with no committed secrets.
- [stub_target.py](./stub_target.py) — Standalone HTTPS server (FastAPI + Uvicorn) simulating `GET /internal/logs` with `X-Internal-Service-Token` check, `since_id`/`limit` cursor handling, nested sensitive data to verify masking, and two distinct users (`STUB_USER_A`, `STUB_USER_B`).
- `.bru` requests:

| Seq | File | Endpoint | Expected Outcome | Main Assertions |
| :---: | :--- | :--- | :---: | :--- |
| `01` | [01-health-200.bru](./01-health-200.bru) | `GET /health` | `200` | `status == "ok"`, `service == "logger"`, `mongodb_connected == true`, `services` |
| `02` | [02-health-405-invalid-method.bru](./02-health-405-invalid-method.bru) | `POST /health` | `405` | `error.code == "METHOD_NOT_ALLOWED"` |
| `03` | [03-poll-now-403-invalid-token.bru](./03-poll-now-403-invalid-token.bru) | `POST /logs/poll-now` | `403` | Invalid token $\rightarrow$ `error.code == "INVALID_INTERNAL_TOKEN"` |
| `04` | [04-poll-now-200.bru](./04-poll-now-200.bru) | `POST /logs/poll-now` | `200` | `polled_services >= 1`, `ingested >= 0` |
| `05` | [05-logs-200-internal-all.bru](./05-logs-200-internal-all.bru) | `GET /logs?limit=20` | `200` | Internal access + recursive `"***"` masking check |
| `06` | [06-logs-200-jwt-scoped.bru](./06-logs-200-jwt-scoped.bru) | `GET /logs?service=gateway&limit=10` | `200` | All events belong to `jwt_sub` and `service == "gateway"` |
| `07` | [07-logs-401-unauthorized.bru](./07-logs-401-unauthorized.bru) | `GET /logs` | `401` | Missing credentials $\rightarrow$ `error.code == "UNAUTHORIZED"` |
| `08` | [08-logs-401-invalid-jwt.bru](./08-logs-401-invalid-jwt.bru) | `GET /logs` | `401` | Malformed Bearer JWT $\rightarrow$ `error.code == "UNAUTHORIZED"` |
| `09` | [09-logs-422-invalid-query.bru](./09-logs-422-invalid-query.bru) | `GET /logs?service=invalid&limit=500` | `422` | `error.code == "VALIDATION_ERROR"` |

---

## 2. Isolated Execution (MongoDB + HTTPS Stub + Logger)

1. **Start a dedicated MongoDB (`mongo:8.0.4`) instance** with credentials configured for the `mesa_logs` database.
2. **Prepare local TLS certificates, an `RS256` key pair, and a temporary internal token** (outside Git-tracked files).
3. **Start the HTTPS stub** in a terminal:
   ```bash
   STUB_INTERNAL_TOKEN="<internal-token>" \
   TLS_CERT_PATH="<stub-cert-path>" \
   TLS_KEY_PATH="<stub-key-path>" \
   STUB_PORT=9443 \
   uv run python src/backend/logger/tests/component/stub_target.py
   ```
4. **Start `logger`** pointing `POLL_TARGETS` to the stub:
   ```bash
   MONGO_URI="mongodb://<user>:<pass>@127.0.0.1:27017/mesa_logs?authSource=mesa_logs" \
   CA_CERT_PATH="<ca-crt-path>" \
   JWT_PUBLIC_KEY_PATH="<jwt-public-pem-path>" \
   INTERNAL_SERVICE_TOKEN="<internal-token>" \
   POLL_TARGETS="gateway=https://127.0.0.1:9443" \
   uv run uvicorn src.backend.logger.app.main:app \
     --host 127.0.0.1 --port 8005 \
     --ssl-certfile "<logger-cert-path>" \
     --ssl-keyfile "<logger-key-path>"
   ```
5. **Configure Bruno** (importing `src/backend/logger/tests/component` with a trusted local CA or local SSL verification for self-signed tests), set `internal_token`, `access_token` (`RS256` JWT with `token_type="access"` and `sub` matching `STUB_USER_A`), and `jwt_sub` in the `local` environment, then run requests `01` → `09` in sequence.

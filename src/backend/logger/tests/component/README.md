# Bruno Component Tests — Logger Service (`src/backend/logger/tests/component`)

Suite di component test isolati per il servizio **`logger`** (`https://localhost:8005`) con copertura `2xx` e `4xx` su tutti gli endpoint dichiarati in [docs/openapi/logger.yaml](../../../../docs/openapi/logger.yaml).

---

## 1. File della Suite

- [bruno.json](./bruno.json) — Metadata della collection Bruno.
- [environments/local.bru](./environments/local.bru) — Variabili ambiente (`base_url`, `access_token`, `internal_token`, `jwt_sub`), senza segreti committati.
- [stub_target.py](./stub_target.py) — Server HTTPS standalone (FastAPI + Uvicorn) che simula `GET /internal/logs` con controllo `X-Internal-Service-Token`, gestione cursore `since_id`/`limit`, dati sensibili annidati per verificare il mascheramento e due utenti distinti (`STUB_USER_A`, `STUB_USER_B`).
- Richieste `.bru`:

| Seq | File | Endpoint | Esito atteso | Asserzioni principali |
| :---: | :--- | :--- | :---: | :--- |
| `01` | [01-health-200.bru](./01-health-200.bru) | `GET /health` | `200` | `status == "ok"`, `service == "logger"`, `mongodb_connected == true`, `services` |
| `02` | [02-health-405-invalid-method.bru](./02-health-405-invalid-method.bru) | `POST /health` | `405` | `error.code == "METHOD_NOT_ALLOWED"` |
| `03` | [03-poll-now-403-invalid-token.bru](./03-poll-now-403-invalid-token.bru) | `POST /logs/poll-now` | `403` | Token errato $\rightarrow$ `error.code == "INVALID_INTERNAL_TOKEN"` |
| `04` | [04-poll-now-200.bru](./04-poll-now-200.bru) | `POST /logs/poll-now` | `200` | `polled_services >= 1`, `ingested >= 0` |
| `05` | [05-logs-200-internal-all.bru](./05-logs-200-internal-all.bru) | `GET /logs?limit=20` | `200` | Accesso interno + verifica ricorsiva mascheramento `"***"` |
| `06` | [06-logs-200-jwt-scoped.bru](./06-logs-200-jwt-scoped.bru) | `GET /logs?service=gateway&limit=10` | `200` | Tutti gli eventi appartengono a `jwt_sub` e `service == "gateway"` |
| `07` | [07-logs-401-unauthorized.bru](./07-logs-401-unauthorized.bru) | `GET /logs` | `401` | Senza credenziali $\rightarrow$ `error.code == "UNAUTHORIZED"` |
| `08` | [08-logs-401-invalid-jwt.bru](./08-logs-401-invalid-jwt.bru) | `GET /logs` | `401` | Bearer JWT malformato $\rightarrow$ `error.code == "UNAUTHORIZED"` |
| `09` | [09-logs-422-invalid-query.bru](./09-logs-422-invalid-query.bru) | `GET /logs?service=invalid&limit=500` | `422` | `error.code == "VALIDATION_ERROR"` |

---

## 2. Esecuzione Isolata (MongoDB + Stub HTTPS + Logger)

1. **Avviare un'istanza MongoDB (`mongo:8.0.4`) dedicata** con credenziali configurate per il database `mesa_logs`.
2. **Preparare certificati TLS locali, coppia chiavi `RS256` e token interno temporaneo** (al di fuori dei file tracciati su Git).
3. **Avviare lo stub HTTPS** in un terminale:
   ```bash
   STUB_INTERNAL_TOKEN="<token-interno>" \
   TLS_CERT_PATH="<path-cert-stub>" \
   TLS_KEY_PATH="<path-key-stub>" \
   STUB_PORT=9443 \
   uv run python src/backend/logger/tests/component/stub_target.py
   ```
4. **Avviare `logger`** puntando `POLL_TARGETS` allo stub:
   ```bash
   MONGO_URI="mongodb://<user>:<pass>@127.0.0.1:27017/mesa_logs?authSource=mesa_logs" \
   CA_CERT_PATH="<path-ca-crt>" \
   JWT_PUBLIC_KEY_PATH="<path-jwt-public-pem>" \
   INTERNAL_SERVICE_TOKEN="<token-interno>" \
   POLL_TARGETS="gateway=https://127.0.0.1:9443" \
   uv run uvicorn src.backend.logger.app.main:app \
     --host 127.0.0.1 --port 8005 \
     --ssl-certfile "<path-cert-logger>" \
     --ssl-keyfile "<path-key-logger>"
   ```
5. **Configurare Bruno** (importando `src/backend/logger/tests/component` con CA locale attendibile o verifica SSL locale per test self-signed), valorizzare nell'environment `local` le variabili `internal_token`, `access_token` (JWT `RS256` con `token_type="access"` e `sub` uguale a `STUB_USER_A`) e `jwt_sub`, quindi eseguire le richieste `01` → `09` in sequenza.

# Bruno Component Tests — Registration Service (`src/backend/registration/tests/component`)

Isolated component test suite for the **`registration`** service (`https://localhost:8001`) with `2xx` and `4xx` coverage across all 5 endpoints defined in [docs/openapi/registration.yaml](../../../../../docs/openapi/registration.yaml).

---

## 1. Endpoint Coverage (`01` → `16`)

| Seq | File | Endpoint | Outcome | Main Assertions |
| :---: | :--- | :--- | :---: | :--- |
| `01` | [01-health-200.bru](./01-health-200.bru) | `GET /health` | `200` | `status == "ok"`, `service == "registration"`, security headers & `X-Request-ID` |
| `02` | [02-health-405-invalid-method.bru](./02-health-405-invalid-method.bru) | `POST /health` | `405` | `error.code == "METHOD_NOT_ALLOWED"` |
| `03` | [03-register-422-invalid-payload.bru](./03-register-422-invalid-payload.bru) | `POST /register` | `422` | `error.code == "VALIDATION_ERROR"`, no echo of rejected password |
| `04` | [04-register-201-with-email.bru](./04-register-201-with-email.bru) | `POST /register` | `201` | `user_id` UUID, `username`, `created_at` UTC `Z` (saves `registered_user_id`) |
| `05` | [05-register-201-without-email.bru](./05-register-201-without-email.bru) | `POST /register` | `201` | Valid registration with `email` omitted |
| `06` | [06-register-409-duplicate.bru](./06-register-409-duplicate.bru) | `POST /register` | `409` | `error.code == "USERNAME_ALREADY_EXISTS"` + `details.username` |
| `07` | [07-bloom-filter-403-bad-token.bru](./07-bloom-filter-403-bad-token.bru) | `GET /internal/bloom-filter` | `403` | `error.code == "INVALID_INTERNAL_TOKEN"` |
| `08` | [08-bloom-filter-200.bru](./08-bloom-filter-200.bru) | `GET /internal/bloom-filter` | `200` | `version >= 3`, `bit_size == 8192`, `hash_count == 5`, non-empty `bitset_b64` |
| `09` | [09-verify-credentials-403-bad-token.bru](./09-verify-credentials-403-bad-token.bru) | `POST /internal/verify-credentials` | `403` | `error.code == "INVALID_INTERNAL_TOKEN"` |
| `10` | [10-verify-credentials-422-extra-field.bru](./10-verify-credentials-422-extra-field.bru) | `POST /internal/verify-credentials` | `422` | `error.code == "VALIDATION_ERROR"` |
| `11` | [11-verify-credentials-401-wrong-password.bru](./11-verify-credentials-401-wrong-password.bru) | `POST /internal/verify-credentials` | `401` | Wrong password $\rightarrow$ `error.code == "INVALID_CREDENTIALS"` |
| `12` | [12-verify-credentials-401-missing-user.bru](./12-verify-credentials-401-missing-user.bru) | `POST /internal/verify-credentials` | `401` | Non-existent user (anti-timing dummy) $\rightarrow$ `INVALID_CREDENTIALS` |
| `13` | [13-verify-credentials-200.bru](./13-verify-credentials-200.bru) | `POST /internal/verify-credentials` | `200` | `valid === true`, `user_id === registered_user_id`, `username` |
| `14` | [14-internal-logs-403-bad-token.bru](./14-internal-logs-403-bad-token.bru) | `GET /internal/logs` | `403` | `error.code == "INVALID_INTERNAL_TOKEN"` |
| `15` | [15-internal-logs-422-invalid-query.bru](./15-internal-logs-422-invalid-query.bru) | `GET /internal/logs` | `422` | `since_id=-1&limit=999` $\rightarrow$ `error.code == "VALIDATION_ERROR"` |
| `16` | [16-internal-logs-200.bru](./16-internal-logs-200.bru) | `GET /internal/logs` | `200` | `next_cursor >= 6`, all 6 event types present, zero password/email/token leaks |

---

## 2. Automated Execution (Single Command)

The [`run_component_tests.sh`](./run_component_tests.sh) script generates an ephemeral CA + TLS certificates, random pepper/token, and temporary SQLite database, starts Uvicorn HTTPS, and runs all 16 requests via `bru` (in pure isolation with an in-memory Redis stub by default, without external container dependencies):

```bash
# From the repository root (full isolated mode)
./src/backend/registration/tests/component/run_component_tests.sh

# Optional: against a real local Redis on port 6379
./src/backend/registration/tests/component/run_component_tests.sh --redis-url redis://127.0.0.1:6379/0

# Optional: custom port or JSON report export
./src/backend/registration/tests/component/run_component_tests.sh --port 18001 --output /tmp/registration_report.json

# Optional: keep HTTPS server alive and print parameters for Bruno Desktop GUI
./src/backend/registration/tests/component/run_component_tests.sh --keep-alive
```

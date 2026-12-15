# Bruno Component Tests — Login Service (`:8002`)

Suite of **20 sequential Bruno requests** to validate all **7 endpoints** of the `login` microservice (`2xx` + `4xx`) in complete isolation, with automated assertions on HTTP status, `RS256` JWT, JWKS, Redis session revocation (`US-05`), and log security.

---

## Isolation & `registration` Stub

To avoid external container dependencies during component tests:
- [stub_registration.py](./stub_registration.py) starts a deterministic HTTPS micro-server that simulates `GET /health`, `GET /internal/bloom-filter`, and `POST /internal/verify-credentials` for user `bruno_login_user` (`BrunoPass!123`), protected by `X-Internal-Service-Token`.
- The runner [run_component_tests.py](./run_component_tests.py) automatically generates:
  1. An **ephemeral CA** and two TLS certificates signed by the same CA (one for the `registration` stub, one for `login`).
  2. An ephemeral **`RS256` JWT** key pair (`jwt_private.pem`, `jwt_public.pem`).
  3. A random `INTERNAL_SERVICE_TOKEN` shared among the stub, `login`, and the Bruno collection.
- By default `login` runs in-memory with `FakeAsyncRedis`, but supports a real Redis instance via `--redis-url`.

---

## Quick Run (Recommended)

```bash
# Standard isolated run (HTTPS + registration stub + FakeAsyncRedis)
./src/backend/login/tests/component/run_component_tests.sh

# Using custom ports (e.g., in parallel with other tests) and JSON report export
./src/backend/login/tests/component/run_component_tests.sh --port 18002 --stub-port 18011 --output /tmp/login_report.json
```

### Running against a real Redis container

```bash
docker run -d --name login_test_redis -p 127.0.0.1:6379:6379 redis:7.4.1-alpine
./src/backend/login/tests/component/run_component_tests.sh --redis-url redis://127.0.0.1:6379/0
docker rm -f login_test_redis
```

### Manual execution with Bruno GUI

```bash
./src/backend/login/tests/component/run_component_tests.sh --keep-alive
```
The runner will print `base_url`, `internal_token`, and `ca_cert_path` to configure in the `local` environment of the Bruno GUI.

---

## Endpoint Coverage (20 Requests)

| Seq | `.bru` File | Endpoint | Status | Verification |
| :-: | :--- | :--- | :-: | :--- |
| `01` | `01-health-200.bru` | `GET /health` | `200` | Liveness + security headers + `X-Request-ID` |
| `02` | `02-health-405-invalid-method.bru` | `POST /health` | `405` | HTTP method not allowed |
| `03` | `03-jwks-200.bru` | `GET /.well-known/jwks.json` | `200` | Valid `RS256` RSA JWK (`n`, `e` without `=` padding) |
| `04` | `04-jwks-405-invalid-method.bru` | `POST /.well-known/jwks.json` | `405` | HTTP method not allowed |
| `05` | `05-token-422-invalid-grant-type.bru` | `POST /token` | `422` | Unsupported `grant_type` without password echo |
| `06` | `06-token-422-short-password.bru` | `POST /token` | `422` | Password < 8 chars without input echo |
| `07` | `07-token-401-bf-miss.bru` | `POST /token` | `401` | Bloom Filter miss (`INVALID_CREDENTIALS`) |
| `08` | `08-token-401-wrong-password.bru` | `POST /token` | `401` | Wrong password rejected by `registration` stub |
| `09` | `09-token-200-login.bru` | `POST /token` | `200` | `RS256` JWT issued (`grant_type` omitted) + saves `access_token` |
| `10` | `10-session-401-no-token.bru` | `GET /session` | `401` | Request missing Bearer JWT |
| `11` | `11-session-200-active.bru` | `GET /session` | `200` | Active session data + saves `session_jti` |
| `12` | `12-internal-session-403-bad-token.bru` | `GET /internal/sessions/{jti}` | `403` | Invalid internal token (`INVALID_INTERNAL_TOKEN`) |
| `13` | `13-internal-session-200-active.bru` | `GET /internal/sessions/{jti}` | `200` | `active: true, revoked: false` |
| `14` | `14-logout-401-invalid-token.bru` | `POST /logout` | `401` | Malformed Bearer JWT |
| `15` | `15-logout-200-revoke.bru` | `POST /logout` | `200` | Session revocation in Redis (`US-05`) |
| `16` | `16-session-401-after-logout.bru` | `GET /session` | `401` | Revoked JWT rejected |
| `17` | `17-internal-session-200-revoked.bru` | `GET /internal/sessions/{jti}` | `200` | `active: false, revoked: true` |
| `18` | `18-internal-logs-403-bad-token.bru` | `GET /internal/logs` | `403` | Invalid internal token |
| `19` | `19-internal-logs-422-invalid-query.bru` | `GET /internal/logs` | `422` | Invalid `since_id`/`limit` query params |
| `20` | `20-internal-logs-200.bru` | `GET /internal/logs` | `200` | All expected events present and zero password/JWT/token leaks |

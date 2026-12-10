# Bruno Component Tests — Login Service (`:8002`)

Suite di **20 richieste Bruno sequenziali** per validare in completo isolamento tutti i **7 endpoint** del microservizio `login` (`2xx` + `4xx`) con asserzioni automatiche su status HTTP, JWT `RS256`, JWKS, revoca sessioni Redis (`US-05`) e sicurezza dei log.

---

## Isolamento & Stub di `registration`

Per evitare dipendenze da container esterni durante i test di componente:
- [stub_registration.py](./stub_registration.py) avvia un micro-server HTTPS deterministico che simula `GET /health`, `GET /internal/bloom-filter` e `POST /internal/verify-credentials` per l'utente `bruno_login_user` (`BrunoPass!123`), protetti da `X-Internal-Service-Token`.
- Il runner [run_component_tests.py](./run_component_tests.py) genera automaticamente:
  1. Una **CA effimera** e due certificati TLS firmati dalla stessa CA (uno per lo stub `registration`, uno per `login`).
  2. Una coppia di chiavi **JWT `RS256`** effimere (`jwt_private.pem`, `jwt_public.pem`).
  3. Un `INTERNAL_SERVICE_TOKEN` casuale condiviso fra stub, `login` e collezione Bruno.
- Di default `login` gira in memoria con `FakeAsyncRedis`, ma supporta un vero Redis via `--redis-url`.

---

## Esecuzione Rapida (Consigliata)

```bash
# Esecuzione isolata standard (HTTPS + stub registration + FakeAsyncRedis)
./src/backend/login/tests/component/run_component_tests.sh

# Usando porte custom (es. in parallelo ad altri test) e export report JSON
./src/backend/login/tests/component/run_component_tests.sh --port 18002 --stub-port 18011 --output /tmp/login_report.json
```

### Esecuzione contro un container Redis reale

```bash
docker run -d --name login_test_redis -p 127.0.0.1:6379:6379 redis:7.4.1-alpine
./src/backend/login/tests/component/run_component_tests.sh --redis-url redis://127.0.0.1:6379/0
docker rm -f login_test_redis
```

### Esecuzione manuale con Bruno GUI

```bash
./src/backend/login/tests/component/run_component_tests.sh --keep-alive
```
Il runner stamperà `base_url`, `internal_token` e `ca_cert_path` da configurare nell'environment `local` della GUI Bruno.

---

## Copertura Endpoint (20 Richieste)

| Seq | File `.bru` | Endpoint | Status | Verifica |
| :-: | :--- | :--- | :-: | :--- |
| `01` | `01-health-200.bru` | `GET /health` | `200` | Liveness + security headers + `X-Request-ID` |
| `02` | `02-health-405-invalid-method.bru` | `POST /health` | `405` | Metodo HTTP non consentito |
| `03` | `03-jwks-200.bru` | `GET /.well-known/jwks.json` | `200` | JWK RSA `RS256` valido (`n`, `e` senza padding `=`) |
| `04` | `04-jwks-405-invalid-method.bru` | `POST /.well-known/jwks.json` | `405` | Metodo HTTP non consentito |
| `05` | `05-token-422-invalid-grant-type.bru` | `POST /token` | `422` | `grant_type` non supportato senza eco password |
| `06` | `06-token-422-short-password.bru` | `POST /token` | `422` | Password < 8 char senza eco input |
| `07` | `07-token-401-bf-miss.bru` | `POST /token` | `401` | Bloom Filter miss (`INVALID_CREDENTIALS`) |
| `08` | `08-token-401-wrong-password.bru` | `POST /token` | `401` | Password errata rifiutata dallo stub `registration` |
| `09` | `09-token-200-login.bru` | `POST /token` | `200` | Rilascio JWT `RS256` (`grant_type` omesso) + salva `access_token` |
| `10` | `10-session-401-no-token.bru` | `GET /session` | `401` | Richiesta priva di Bearer JWT |
| `11` | `11-session-200-active.bru` | `GET /session` | `200` | Dati sessione attiva + salva `session_jti` |
| `12` | `12-internal-session-403-bad-token.bru` | `GET /internal/sessions/{jti}` | `403` | Token interno errato (`INVALID_INTERNAL_TOKEN`) |
| `13` | `13-internal-session-200-active.bru` | `GET /internal/sessions/{jti}` | `200` | `active: true, revoked: false` |
| `14` | `14-logout-401-invalid-token.bru` | `POST /logout` | `401` | Bearer JWT malformato |
| `15` | `15-logout-200-revoke.bru` | `POST /logout` | `200` | Revoca sessione su Redis (`US-05`) |
| `16` | `16-session-401-after-logout.bru` | `GET /session` | `401` | JWT revocato rifiutato |
| `17` | `17-internal-session-200-revoked.bru` | `GET /internal/sessions/{jti}` | `200` | `active: false, revoked: true` |
| `18` | `18-internal-logs-403-bad-token.bru` | `GET /internal/logs` | `403` | Token interno errato |
| `19` | `19-internal-logs-422-invalid-query.bru` | `GET /internal/logs` | `422` | Query params `since_id`/`limit` invalidi |
| `20` | `20-internal-logs-200.bru` | `GET /internal/logs` | `200` | Tutti gli eventi presenti e zero leak di password/JWT/token |

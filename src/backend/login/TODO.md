# TODO — Login Service (`src/backend/login`)

**Owner**: Simone Infantino  
**Porta interna HTTPS**: `8002`  
**Datastore dedicato**: `Redis` (`login-redis:6379`)  
**Riferimenti**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/login.yaml](../../../docs/openapi/login.yaml)

---

## 1. Setup Infrastruttura & Dipendenze
- [x] Creare `requirements.txt` con le versioni bloccate di [requirements-common.txt](../../../requirements-common.txt) (`fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `httpx==0.29.0`, `PyJWT[crypto]==2.15.1`, `cryptography==51.0.0`, `redis==8.2.0`, `python-multipart==0.0.34`).
- [x] Scrivere `Dockerfile` (`python:3.12.8-slim`, `USER appuser` UID `10001`) con avvio Uvicorn HTTPS sulla porta `8002`.
- [x] Creare `app/config.py`: caricare `REDIS_URL`, `REGISTRATION_URL` (`https://registration:8001`), `CA_CERT_PATH`, `JWT_PRIVATE_KEY_PATH`, `JWT_PUBLIC_KEY_PATH`, `JWT_TTL_SECONDS` (`1800`), `INTERNAL_SERVICE_TOKEN`.

## 2. Bloom Filter Cache & Verifica Credenziali (`app/bloom_client.py`, `app/service.py`)
- [x] All'avvio (e quando la cache su `login-redis` supera `BF_TTL_SECONDS=5`), scaricare lo snapshot da `GET https://registration:8001/internal/bloom-filter` con `X-Internal-Service-Token` e salvarlo in `login-redis` (`bf:snapshot`).
- [x] Durante `POST /token`:
  1. Verificare localmente lo `username` sul Bloom Filter in cache (refresh rapido se assente ma stale > 5s per evitare falsi negativi su registrazioni appena effettuate).
  2. Se il Bloom Filter restituisce **assente** $\rightarrow$ rispondere immediatamente `401 Unauthorized` (`INVALID_CREDENTIALS`) **senza** chiamare `registration`.
  3. Se il Bloom Filter restituisce **forse presente** $\rightarrow$ chiamare `POST https://registration:8001/internal/verify-credentials` tramite `httpx` HTTPS verificato e gestire la risposta JSON con `match ... case`.

## 3. Emissione JWT `RS256`, Sessioni Redis & JWKS (`app/security.py`, `app/repository.py`)
- [x] Firmare JWT `RS256` con `jwt_private.pem` contenente:
  - `sub` (`user_id`), `username`, `jti` (UUIDv4), `iat`, `exp` (`now + 1800s`), `token_type: "access"`.
- [x] Salvare in `login-redis` la chiave `session:{jti}` con TTL = `expires_in` (es. JSON `{user_id, username, active: true}`).
- [x] Su `POST /logout`: verificare JWT, impostare `revoked:{jti}` in `login-redis` (con TTL residuo fino a `exp`) ed eliminare `session:{jti}` (**US-05**).
- [x] Costruire e servire `GET /.well-known/jwks.json` estraendo `n` e `e` (Base64URL) da `jwt_public.pem`.

## 4. Log Buffer per Pull di `logger` (`app/log_buffer.py`)
- [x] Registrare eventi (`LOGIN_SUCCESS`, `LOGIN_BF_MISS`, `LOGIN_FAILED_CREDENTIALS`, `LOGOUT`, `BF_REFRESHED`) nel ring-buffer locale (mai salvare password o JWT completi!).
- [x] Esporre `GET /internal/logs?since_id=0&limit=200` protetto da `X-Internal-Service-Token`.

## 5. Endpoint REST (`app/routes.py`, `app/main.py`)
- [x] `GET /health` $\rightarrow$ `200 OK`
- [x] `POST /token`: accetta `application/x-www-form-urlencoded` (OAuth2 Password Grant: `username`, `password`, `grant_type` opzionale `"password"`), restituisce `{"access_token", "token_type": "bearer", "expires_in": 1800}` | `401` | `422`.
- [x] `POST /logout` (Bearer JWT) $\rightarrow$ `200 OK` | `401` (se già revocato/scaduto).
- [x] `GET /session` (Bearer JWT) $\rightarrow$ `200 OK` `{user_id, username, jti, expires_at}` | `401`.
- [x] `GET /.well-known/jwks.json` $\rightarrow$ `200 OK`.
- [x] `GET /internal/sessions/{jti}` (`X-Internal-Service-Token`) $\rightarrow$ `200 OK` `{"jti", "active", "revoked"}` | `403`.
- [x] `GET /internal/logs` (`X-Internal-Service-Token`).

## 6. Verifica & Testing
- [x] Unit test in `src/backend/login/tests/unit/`: firma/verifica JWT `RS256`, revoca su Redis, gestione risposta `registration` con `match ... case`, shortcut BF miss.
- [x] Bruno component tests in `src/backend/login/tests/component/`: `2xx` e `4xx` su `/token`, `/logout`, `/session`, `/internal/sessions/{jti}`, `/internal/logs` (usando mock/stub di `registration` per test isolati, documentato nel README).
- [x] Eseguire `./scripts/run_tests.sh service login` e `./scripts/run_tests.sh security login`.

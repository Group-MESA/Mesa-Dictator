# TODO — API Gateway (`src/backend/gateway`)

**Owner**: Antonio Tamborrino  
**Porta HTTPS esposta**: `8443` (`https://localhost:8443`)  
**Datastore**: Nessuno (stateless)  
**Riferimenti**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/gateway.yaml](../../../docs/openapi/gateway.yaml)

---

## 1. Setup Infrastruttura & Dipendenze
- [x] Copiare [requirements-common.txt](../../../requirements-common.txt) in `requirements.txt` (solo versioni `==` bloccate: `fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `httpx==0.29.0`, `PyJWT[crypto]==2.15.1`, `cryptography==51.0.0`, `python-multipart==0.0.34`).
- [x] Scrivere `Dockerfile` basato su `python:3.12.8-slim` con utente non-root `appuser` (`UID 10001`) che avvia Uvicorn in HTTPS (`--ssl-certfile secrets/gateway.crt --ssl-keyfile secrets/gateway.key --port 8443`, relative a `WORKDIR`).
- [x] Creare `app/config.py`: caricare URL HTTPS dei 4 servizi target (`registration:8001`, `login:8002`, `cards_team:8003`, `duels:8004`), path `CA_CERT_PATH`, `JWT_PUBLIC_KEY_PATH`, `INTERNAL_SERVICE_TOKEN`, `ALLOWED_ORIGIN` (`https://localhost:4173`, `http://localhost:4173`), con errore immediato se mancanti.

## 2. Sicurezza, JWT & Rate Limiting (`app/security.py`, `app/middleware.py`)
- [x] Implementare verifica locale JWT `RS256` con `PyJWT` e `jwt_public.pem` (controllo firma, `exp`, `token_type == "access"`, estrazione `sub` e `jti`).
- [x] Per le rotte protette, verificare la revoca sessione su `login` tramite `httpx.AsyncClient(verify=CA_CERT_PATH)` verso `GET https://login:8002/internal/sessions/{jti}` con header `X-Internal-Service-Token`. Se scaduto, invalido o revocato $\rightarrow$ `401 Unauthorized` (formato errore uniforme da `GUIDELINE.md`).
- [x] Implementare middleware `X-Request-ID` (genera UUID se assente) e security headers (`Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`).
- [x] Implementare CORS ristretto al solo origin del frontend standalone.
- [x] Implementare rate limiter in-memory sliding window per IP sulle rotte `/api/v1/auth/register` e `/api/v1/auth/token` (es. max 20 req/min $\rightarrow$ `429 Too Many Requests`).

## 3. Log Buffer per Pull di `logger` (`app/log_buffer.py`)
- [x] Implementare un ring-buffer async in memoria (es. `collections.deque(maxlen=1000)`) con ID incrementale `event_id` e timestamp UTC.
- [x] Registrare eventi strutturati di routing/sicurezza (es. `GATEWAY_AUTH_REJECTED`, `GATEWAY_RATE_LIMITED`, `GATEWAY_UPSTREAM_ERROR`), senza mai salvare password o token `Bearer`.
- [x] Esporre `GET /internal/logs?since_id=0&limit=200` protetto da `X-Internal-Service-Token` (usato dal polling di `logger`).

## 4. Routing & Proxy (`app/routes.py`, `app/main.py`)
- [x] Esporre `GET /health` $\rightarrow$ `{"status": "ok", "service": "gateway"}`.
- [x] Implementare dispatch proxy tramite `match ... case` su path/route configurate verso:
  - `registration`: `POST /api/v1/auth/register` $\rightarrow$ `/register`
  - `login`: `POST /api/v1/auth/token` (form-urlencoded), `POST /api/v1/auth/logout`, `GET /api/v1/auth/session`
  - `cards_team`: `/api/v1/player/*`, `/api/v1/cards*` (incluso streaming binario `GET /cards/{card_id}/image` e `multipart/form-data` `PUT /player/avatar`), `/api/v1/collection`, `/api/v1/team*`
  - `duels`: `/api/v1/encounters`, `/api/v1/duels*`
- [x] Inoltrare `Authorization`, `X-Request-ID` e gestire timeout/errori upstream (`httpx.RequestError` $\rightarrow$ `502 Bad Gateway` nel formato JSON uniforme).
- [x] **Non** esporre rotte verso `logger` (mantiene il DAG aciclico!).

## 5. Verifica & Testing
- [x] Scrivere unit test in `src/backend/gateway/tests/unit/` (rate limiter, verifica JWT valido/scaduto/revocato, mapping errori con `match ... case`, `X-Request-ID`).
- [ ] Collaborare con il team per completare `tests/integration/bruno/` e `tests/system/locust/locustfile.py` puntando solo a `https://localhost:8443`.
- [x] Eseguire `./scripts/run_tests.sh unit gateway` e `./scripts/run_tests.sh security gateway`.

# TODO — Logger Service (`src/backend/logger`)

**Owner**: Mario Stabile *(anche owner di Infrastruttura, Segreti & `compose.yaml` nel [TODO generale](../../../TODO.md))*  
**Porta interna HTTPS**: `8005`  
**Datastore dedicato**: `MongoDB` (`logger-mongo:27017`, database `mesa_logs`, collections `events` e `poll_cursors`)  
**Riferimenti**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/logger.yaml](../../../docs/openapi/logger.yaml)

---

## 1. Setup Infrastruttura & Dipendenze
- [x] Creare `requirements.txt` con versioni bloccate di [requirements-common.txt](../../../requirements-common.txt) (`fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `httpx==0.29.0`, `PyJWT[crypto]==2.15.1`, `pymongo==4.20.2`, `motor==3.7.1`).
- [x] Scrivere `Dockerfile` (`python:3.12.8-slim`, `USER appuser` UID `10001`) con Uvicorn HTTPS sulla porta `8005`.
- [x] Creare `app/config.py`: `MONGO_URI` (con credenziali non-root per MongoDB), `MONGO_DB` (`mesa_logs`), `POLL_INTERVAL_SECONDS` (`5`), `POLL_TARGETS` (`gateway:8443`, `registration:8001`, `login:8002`, `cards_team:8003`, `duels:8004`), `CA_CERT_PATH`, `JWT_PUBLIC_KEY_PATH`, `INTERNAL_SERVICE_TOKEN`.

## 2. Pull Scheduler Periodico (`app/poller.py`)
- [x] All'avvio (`lifespan`), avviare un background `asyncio.Task` che ogni `POLL_INTERVAL_SECONDS` (5s) interroga in parallelo tutti i target configurati:
  - `GET https://<service>:<port>/internal/logs?since_id=<last_cursor>&limit=200` con header `X-Internal-Service-Token`.
  - Verifica TLS tramite `CA_CERT_PATH`.
  - Gestire resilienza: se un singolo servizio è momentaneamente offline/timeout (`httpx.RequestError`), loggare l'errore localmente e continuare con gli altri servizi senza far crashare `logger`.
- [x] Usare **`match ... case`** per parsare il payload ricevuto (`case {"next_cursor": int(next_c), "events": list(events)}: ...`) e normalizzare ciascun evento.
- [x] Aggiornare il cursore per servizio nella collection MongoDB `poll_cursors` solo dopo il salvataggio riuscito degli eventi (idempotenza tramite indice univoco `(service, event_id)`!).

## 3. Sanitizzazione & Persistenza MongoDB (`app/sanitizer.py`, `app/repository.py`)
- [x] Implementare sanitizzazione ricorsiva con `match ... case` sui metadata degli eventi per mascherare (`"***"`) eventuali chiavi sensibili (`password`, `token`, `access_token`, `authorization`, `secret`, `dek`, `kek`, `wrapped_dek`, `pepper`).
- [x] Creare indici MongoDB all'avvio:
  - Indice univoco composto `(service, event_id)` su `events` (evita duplicati se un ciclo si ripete).
  - Indici su `user_id`, `timestamp`, `event_type`.

## 4. Sicurezza & Endpoint REST (`app/security.py`, `app/routes.py`)
- [x] `GET /health` $\rightarrow$ `200 OK` con stato connessione MongoDB e timestamp dell'ultimo pull riuscito per ciascun servizio.
- [x] `GET /logs` (Bearer JWT oppure `X-Internal-Service-Token`):
  - Query params validati con Pydantic (`service`, `event_type`, `limit` 1..100).
  - Se chiamato con Bearer JWT: filtrare **obbligatoriamente** per `user_id == claims["sub"]` (zero accesso ai log altrui!).
  - Se chiamato con `X-Internal-Service-Token`: consente query anche senza filtro utente (per audit/testing).
- [x] `POST /logs/poll-now` (`X-Internal-Service-Token`): esegue subito un ciclo completo di polling e restituisce `{"polled_services": ..., "ingested": ...}` (fondamentale per rendere deterministici i test Bruno!).

## 5. Verifica & Testing
- [x] Unit test in `src/backend/logger/tests/unit/`: sanitizzazione ricorsiva con `match ... case`, avanzamento cursori, gestione target offline durante il pull.
- [ ] Bruno component tests in `src/backend/logger/tests/component/`: `2xx` e `4xx` per `/health`, `/logs`, `/logs/poll-now` (collection e `stub_target.py` creati; resta l'esecuzione live contro MongoDB + certificati TLS locali).
- [x] Eseguire `./scripts/run_tests.sh unit logger` e `./scripts/run_tests.sh security logger`.

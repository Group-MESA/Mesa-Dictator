# TODO — Monster Tamers (Gruppo MESA) — Checklist Generale di Consegna

**Scadenza ufficiale**: `15 Dicembre` (consegna su branch **`main`**)  
**Documenti di riferimento**: [GUIDELINE.md](./GUIDELINE.md) · [docs/api-contracts.md](./docs/api-contracts.md) · [docs_blob/functional_requirements_updated.pdf](./docs_blob/functional_requirements_updated.pdf) · [docs_blob/Towards_the_Deadline_2026-27.pdf](./docs_blob/Towards_the_Deadline_2026-27.pdf)

---

## 1. Infrastruttura, Segreti & Docker Compose — Owner: **Mario** (Priorità Immediata)
- [x] Creare script `scripts/generate_secrets.sh` (o `uv run python scripts/generate_secrets.py`) per generare in `./secrets/` (gitignored):
  - CA self-signed (`ca.crt`, `ca.key`) + certificati TLS firmati dalla CA per `gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`.
  - Coppia chiavi JWT `RS256` (`jwt_private.pem`, `jwt_public.pem`).
  - `INTERNAL_SERVICE_TOKEN`, `PASSWORD_PEPPER`, `DB_MASTER_KEY`, credenziali non-root per `logger-mongo`.
- [x] Creare `compose.yaml` alla root con:
  - I 6 servizi backend (`gateway:8443`, `registration:8001`, `login:8002`, `cards_team:8003`, `duels:8004`, `logger:8005`).
  - Datastore dedicati: `registration-redis`, `login-redis`, `duels-redis` (con `--appendonly yes --appendfsync always`), `logger-mongo` (`mongo:8.0.4`).
  - Volumi persistenti separati per ogni servizio (`registration/db`, `cards_team/db`, `duels/db`, `duels-redis`, `logger-mongo`).
  - Rete Docker interna dedicata e `healthcheck` su `/health`.
- [x] Creare `Dockerfile` standalone per [src/frontend](./src/frontend) (eseguibile separatamente con `docker build` + `docker run`, **fuori** da `compose.yaml`, chiamando solo `https://localhost:8443`).

## 2. Implementazione Servizi (vedi `TODO.md` dedicati)
- [ ] **Gateway (Antonio)**: [src/backend/gateway/TODO.md](./src/backend/gateway/TODO.md)
- [ ] **Registration (Simone)**: [src/backend/registration/TODO.md](./src/backend/registration/TODO.md)
- [ ] **Login (Simone)**: [src/backend/login/TODO.md](./src/backend/login/TODO.md)
- [x] **Cards & Team (Enrico)**: [src/backend/cards_team/TODO.md](./src/backend/cards_team/TODO.md)
- [x] **Duels (Enrico)**: [src/backend/duels/TODO.md](./src/backend/duels/TODO.md)
- [x] **Logger (Mario)**: [src/backend/logger/TODO.md](./src/backend/logger/TODO.md)
- [ ] **Frontend Standalone (Enrico + team)**: [src/frontend/TODO.md](./src/frontend/TODO.md)

## 3. User Stories da Implementare & Verificare End-to-End

### RED — Obbligatorie
- [ ] **US-01**: Creazione account (`POST /api/v1/auth/register`) con Argon2id + pepper, cifratura DEK/KEK e aggiornamento Bloom Filter.
- [ ] **US-02**: Login OAuth2 Password Grant (`POST /api/v1/auth/token`) con Bloom Filter check + JWT `RS256`.
- [x] **US-03**: Ripristino stato e progressi al rientro (`GET /api/v1/player/profile`, `GET /api/v1/duels/active`).
- [x] **US-09**: Visualizzazione carte possedute (`GET /api/v1/collection`).
- [x] **US-10**: Consultazione catalogo completo carte (`GET /api/v1/cards`).
- [x] **US-11**: Dettagli e immagine singola carta (`GET /api/v1/cards/{card_id}`, `GET /api/v1/cards/{card_id}/image`).
- [x] **US-12**: Assegnazione carta reward a fine vittoria (`duels -> cards_team`, stage ripetibili, Boss `gabibbo` escluso dai drop).
- [x] **US-14**: Creazione team da 5 carte possedute (`PUT /api/v1/team`).
- [x] **US-15**: Sostituzione/rimozione carte nel team (`PUT /api/v1/team`, `PATCH /api/v1/team/swap`).
- [x] **US-16**: Validazione regole team con motivo esplicito (`POST /api/v1/team/validate`, `PUT /api/v1/team`).
- [x] **US-17**: Lista encounter lineare (`stage_1`..`stage_8` Boss Gabibbo) con difficoltà, team nemico, reward rate, `escape_probability: 1.0`, stato sblocco (`GET /api/v1/encounters`).
- [x] **US-18**: Avvio encounter con 3 carte in campo + 2 in riserva (`POST /api/v1/duels`).
- [x] **US-19**: Risoluzione scontro secondo regole (danno, Carisma, Faction Bonus solo su tavolo omogeneo `DX`/`SX`, passive Lv.3 + Boss Gabibbo).
- [x] **US-20**: Visualizzazione risultato finale encounter e team usato (`GET /api/v1/duels/{duel_id}`).
- [x] **US-23**: Lista encounter completati (`GET /api/v1/duels/history`).
- [x] **US-24**: Dettagli e statistiche singolo encounter passato (`GET /api/v1/duels/history/{duel_id}`).
- [ ] **US-28**: Interfaccia utente SvelteKit standalone utilizzabile senza tool tecnici.

### YELLOW — Obbligatorie
- [ ] **US-05**: Protezione sessione/account: token scaduto, invalido o revocato via logout $\rightarrow$ `401 Unauthorized` su tutte le rotte protette.
- [x] **US-06**: Ricezione automatica di 5 carte starter Lv.1 all'inizializzazione (`POST /api/v1/player/initialize`).
- [x] **US-25**: Persistenza crash-safe su `duels-redis` (AOF) + checkpoint `duels.db` per riprendere il duello esatto dalla FSM (`GET /api/v1/duels/active`).

### GREEN — Opzionali Implementate (Bonus Points)
- [x] **US-04**: Upload/visualizzazione avatar giocatore con controllo magic bytes e size max 2 MiB (`PUT/GET /api/v1/player/avatar`).
- [x] **US-08**: Scelta fazione iniziale `DX` / `SX` con bonus attivo su tavolo omogeneo.
- [x] **US-21**: Fuga volontaria `ESCAPE` assicurata al 100% senza tiro probabilistico (`POST /api/v1/duels/{duel_id}/action`).
- [x] **US-22**: Azioni tattiche a turno (`ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, `ESCAPE`) via `match ... case` e pacchetti JSON `DuelStateSnapshot`.

### GREEN — Dichiarate Not Supported
- `US-07`, `US-13`, `US-26`, `US-27` (già marcate *NOT SUPPORTED* in [docs_blob/acceptance-criteria.pdf](./docs_blob/acceptance-criteria.pdf)).

## 4. Testing & Analisi di Sicurezza
- [x] **Unit Tests**: collocati in `./src/backend/<service>/tests/unit/` e verificabili con `./scripts/run_tests.sh unit [service|all]` (`uv run python -m pytest`).
- [ ] **Bruno Component Tests**: collocati in `./src/backend/<service>/tests/component/` (`2xx` + `4xx` per ogni endpoint su `registration`, `login`, `cards_team`, `duels`, `logger`, eseguibili con `./scripts/run_tests.sh component [service|all]`) ed esportare i JSON in `./docs/bruno/`.
- [x] **Integration Tests (Bruno + Pytest)**: completati flusso end-to-end 30 richieste in `./tests/integration/bruno/` e suite `./tests/integration/test_gateway_integration.py` contro `https://localhost:8443` (`./scripts/run_tests.sh integration`; resta l'export JSON in `./docs/bruno/`).
- [x] **System & Locust Performance Tests**: completati `./tests/system/test_generate_secrets.py`, `./tests/system/test_system_e2e.py` (hardening/non-root/TLS, crash recovery `US-25`, pull `logger` su MongoDB, smoke Locust) e `./tests/system/locust/locustfile.py` sincronizzato con `./docs/locust/locustfile.py`.
- [x] **Security Scans & CI**:
  - `uv run python -m bandit -r src/backend/*/app -ll -ii` (0 issue High/Medium).
  - `uv run python -m pip_audit -r requirements-common.txt` e `src/backend/<service>/requirements.txt` (0 CVE note).
  - `trivy fs` e `trivy image` (`--severity HIGH,CRITICAL --ignore-unfixed --exit-code 1`) su tutte le 6 immagini backend (`./scripts/run_tests.sh trivy all`, 0 vulnerabilità Critical/High fixabili).
  - Integrati in `.github/workflows/ci.yml` (`unit-tests` → `security-checks` → `integration-and-system-tests` + `frontend-check`) e sincronizzati in `./docs/ci/ci.yml`.

## 5. Documentazione & Consegna Finale (`docs/` + `README.md` + `main`)
- [ ] **Backlog Completato**: aggiornare/esportare il foglio ufficiale `Monster_Tamers_Backlog` in `./docs/` allineando `US-21` (`ESCAPE` 100%), `US-17` (sequenza lineare + Boss Gabibbo), acceptance criteria e dipendenze.
- [ ] **README.md**: scrivere sezione completa *Get Started*, prerequisiti, generazione `secrets/`, avvio `docker compose up`, avvio container standalone `frontend`, esecuzione Bruno component + integration, Locust, Bandit/pip-audit/Trivy, reset volumi/DB e troubleshooting.
- [ ] **Final Report PDF (`./docs/report.pdf`)**: scrivere in inglese seguendo la struttura di [Towards_the_Deadline_2026-27.pdf](./docs_blob/Towards_the_Deadline_2026-27.pdf) (diagrammi, tabelle US/endpoint, Game Rules, Game Flow, Testing, Security Data/Auth/Analyses/STRIDE Threat Model, Use of Generative AI, Additional Features).
- [ ] **Verifica Clean Clone su `main`**: fare merge `dev -> main`, clonare in una cartella pulita e verificare che tutto parta e passi tutti i test seguendo solo il `README.md`.

# TODO — Monster Tamers (MESA Group) — General Delivery Checklist

**Official deadline**: `December 15` (delivery on branch **`main`**)  
**Reference documents**: [GUIDELINE.md](./GUIDELINE.md) · [docs/api-contracts.md](./docs/api-contracts.md) · [docs_blob/functional_requirements_updated.pdf](./docs_blob/functional_requirements_updated.pdf) · [docs_blob/Towards_the_Deadline_2026-27.pdf](./docs_blob/Towards_the_Deadline_2026-27.pdf)

---

## 1. Infrastructure, Secrets & Docker Compose — Owner: **Mario** (Immediate Priority)
- [x] Create `scripts/generate_secrets.sh` (or `uv run python scripts/generate_secrets.py`) to generate in `./secrets/` (gitignored):
  - Self-signed CA (`ca.crt`, `ca.key`) + CA-signed TLS certificates for `gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`.
  - `RS256` JWT key pair (`jwt_private.pem`, `jwt_public.pem`).
  - `INTERNAL_SERVICE_TOKEN`, `PASSWORD_PEPPER`, `DB_MASTER_KEY`, non-root credentials for `logger-mongo`.
- [x] Create `compose.yaml` at the root with:
  - The 6 backend services (`gateway:8443`, `registration:8001`, `login:8002`, `cards_team:8003`, `duels:8004`, `logger:8005`).
  - Dedicated datastores: `registration-redis`, `login-redis`, `duels-redis` (with `--appendonly yes --appendfsync always`), `logger-mongo` (`mongo:8.0.4`).
  - Separate persistent volumes per service (`registration/db`, `cards_team/db`, `duels/db`, `duels-redis`, `logger-mongo`).
  - Dedicated internal Docker network and `healthcheck` on `/health`.
- [x] Create standalone `Dockerfile` for [src/frontend](./src/frontend) (runnable separately with `docker build` + `docker run`, **outside** `compose.yaml`, calling only `https://localhost:8443`).

## 2. Service Implementation (see dedicated `TODO.md` files)
- [ ] **Gateway (Antonio)**: [src/backend/gateway/TODO.md](./src/backend/gateway/TODO.md)
- [ ] **Registration (Simone)**: [src/backend/registration/TODO.md](./src/backend/registration/TODO.md)
- [ ] **Login (Simone)**: [src/backend/login/TODO.md](./src/backend/login/TODO.md)
- [x] **Cards & Team (Enrico)**: [src/backend/cards_team/TODO.md](./src/backend/cards_team/TODO.md)
- [x] **Duels (Enrico)**: [src/backend/duels/TODO.md](./src/backend/duels/TODO.md)
- [x] **Logger (Mario)**: [src/backend/logger/TODO.md](./src/backend/logger/TODO.md)
- [ ] **Standalone Frontend (Enrico + team)**: [src/frontend/TODO.md](./src/frontend/TODO.md)

## 3. User Stories to Implement & Verify End-to-End

### RED — Mandatory
- [ ] **US-01**: Account creation (`POST /api/v1/auth/register`) with Argon2id + pepper, DEK/KEK encryption, and Bloom Filter update.
- [ ] **US-02**: OAuth2 Password Grant login (`POST /api/v1/auth/token`) with Bloom Filter check + `RS256` JWT.
- [x] **US-03**: Restore state and progress on return (`GET /api/v1/player/profile`, `GET /api/v1/duels/active`).
- [x] **US-09**: View owned cards (`GET /api/v1/collection`).
- [x] **US-10**: Browse full card catalog (`GET /api/v1/cards`).
- [x] **US-11**: Single card details and image (`GET /api/v1/cards/{card_id}`, `GET /api/v1/cards/{card_id}/image`).
- [x] **US-12**: Grant reward card upon victory (`duels -> cards_team`, repeatable stages, Boss `gabibbo` excluded from drops).
- [x] **US-14**: Create 5-card team from owned cards (`PUT /api/v1/team`).
- [x] **US-15**: Swap/replace cards in team (`PUT /api/v1/team`, `PATCH /api/v1/team/swap`).
- [x] **US-16**: Validate team rules with explicit reason (`POST /api/v1/team/validate`, `PUT /api/v1/team`).
- [x] **US-17**: Linear encounter list (`stage_1`..`stage_8` Boss Gabibbo) with difficulty, enemy team, reward rate, `escape_probability: 1.0`, unlock status (`GET /api/v1/encounters`).
- [x] **US-18**: Start encounter with 3 cards on field + 2 on bench (`POST /api/v1/duels`).
- [x] **US-19**: Resolve combat according to rules (damage, Charisma, Faction Bonus only on homogeneous `DX`/`SX` field, Lv.3 passives + Boss Gabibbo).
- [x] **US-20**: View final encounter result and team used (`GET /api/v1/duels/{duel_id}`).
- [x] **US-23**: List completed encounters (`GET /api/v1/duels/history`).
- [x] **US-24**: Details and stats of a single past encounter (`GET /api/v1/duels/history/{duel_id}`).
- [ ] **US-28**: Standalone SvelteKit UI usable without technical tools.

### YELLOW — Mandatory
- [ ] **US-05**: Session/account protection: expired, invalid, or logged-out revoked token $\rightarrow$ `401 Unauthorized` on all protected routes.
- [x] **US-06**: Automatic grant of 5 Lv.1 starter cards on initialization (`POST /api/v1/player/initialize`).
- [x] **US-25**: Crash-safe persistence on `duels-redis` (AOF) + `duels.db` checkpoint to resume the exact duel from the FSM (`GET /api/v1/duels/active`).

### GREEN — Optional Implemented (Bonus Points)
- [x] **US-04**: Player avatar upload/view with magic bytes check and 2 MiB max size (`PUT/GET /api/v1/player/avatar`).
- [x] **US-08**: Initial faction choice `DX` / `SX` with active bonus on homogeneous field.
- [x] **US-21**: Voluntary `ESCAPE` guaranteed at 100% with no probability roll (`POST /api/v1/duels/{duel_id}/action`).
- [x] **US-22**: Turn-based tactical actions (`ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, `ESCAPE`) via `match ... case` and `DuelStateSnapshot` JSON payloads.

### GREEN — Declared Not Supported
- `US-07`, `US-13`, `US-26`, `US-27` (already marked *NOT SUPPORTED* in [docs_blob/acceptance-criteria.pdf](./docs_blob/acceptance-criteria.pdf)).

## 4. Testing & Security Analysis
- [x] **Unit Tests**: located in `./src/backend/<service>/tests/unit/` and runnable via `./scripts/run_tests.sh unit [service|all]` (`uv run python -m pytest`).
- [ ] **Bruno Component Tests**: located in `./src/backend/<service>/tests/component/` (`2xx` + `4xx` for every endpoint on `registration`, `login`, `cards_team`, `duels`, `logger`, runnable via `./scripts/run_tests.sh component [service|all]`) and export JSONs to `./docs/bruno/`.
- [x] **Integration Tests (Bruno + Pytest)**: completed 30-request end-to-end flow in `./tests/integration/bruno/` and `./tests/integration/test_gateway_integration.py` suite against `https://localhost:8443` (`./scripts/run_tests.sh integration`; JSON export to `./docs/bruno/` remains).
- [x] **System & Locust Performance Tests**: completed `./tests/system/test_generate_secrets.py`, `./tests/system/test_system_e2e.py` (hardening/non-root/TLS, `US-25` crash recovery, `logger` pull to MongoDB, Locust smoke), and `./tests/system/locust/locustfile.py` synced with `./docs/locust/locustfile.py`.
- [x] **Security Scans & CI**:
  - `uv run python -m bandit -r src/backend/*/app -ll -ii` (0 High/Medium issues).
  - `uv run python -m pip_audit -r requirements-common.txt` and `src/backend/<service>/requirements.txt` (0 known CVEs).
  - `trivy fs` and `trivy image` (`--severity HIGH,CRITICAL --ignore-unfixed --exit-code 1`) across all 6 backend images (`./scripts/run_tests.sh trivy all`, 0 fixable Critical/High vulnerabilities).
  - Integrated in `.github/workflows/ci.yml` (`unit-tests` → `security-checks` → `integration-and-system-tests` + `frontend-check`) and synced in `./docs/ci/ci.yml`.

## 5. Documentation & Final Delivery (`docs/` + `README.md` + `main`)
- [ ] **Completed Backlog**: update/export the official `Monster_Tamers_Backlog` sheet into `./docs/`, aligning `US-21` (`ESCAPE` 100%), `US-17` (linear sequence + Boss Gabibbo), acceptance criteria, and dependencies.
- [ ] **README.md**: write complete *Get Started* section, prerequisites, `secrets/` generation, `docker compose up` startup, standalone `frontend` container startup, running Bruno component + integration tests, Locust, Bandit/pip-audit/Trivy, volume/DB reset, and troubleshooting.
- [ ] **Final Report PDF (`./docs/report.pdf`)**: write in English following the structure of [Towards_the_Deadline_2026-27.pdf](./docs_blob/Towards_the_Deadline_2026-27.pdf) (diagrams, US/endpoint tables, Game Rules, Game Flow, Testing, Security Data/Auth/Analyses/STRIDE Threat Model, Use of Generative AI, Additional Features).
- [ ] **Clean Clone Verification on `main`**: merge `dev -> main`, clone into a clean directory, and verify everything starts and passes all tests following only `README.md`.

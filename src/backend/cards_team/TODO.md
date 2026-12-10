# TODO — Cards & Team Service (`src/backend/cards_team`)

**Owner**: Enrico Fiasco  
**Internal HTTPS Port**: `8003`  
**Dedicated Datastore**: `SQLite` encrypted at-rest (`db/cards_team.db`) + `avatars/` directory + `cards/catalog.json` & `cards/img/` (read-only)  
**References**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/cards_team.yaml](../../../docs/openapi/cards_team.yaml) · [cards/catalog.json](../../../cards/catalog.json)

---

## 1. Infrastructure & Dependencies Setup
- [x] Create `requirements.txt` with pinned versions from [requirements-common.txt](../../../requirements-common.txt) (`fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `PyJWT[crypto]==2.15.1`, `cryptography==51.0.0`, `aiosqlite==0.22.1`, `python-multipart==0.0.34`).
- [x] Write `Dockerfile` (`python:3.12.8-slim`, `USER appuser` UID `10001`) with Uvicorn HTTPS on port `8003`.
- [x] Create `app/config.py`: `SQLITE_PATH`, `CATALOG_PATH` (`./cards/catalog.json`), `CARDS_IMG_DIR` (`./cards/img`), `AVATARS_DIR` (`./avatars`), `DB_MASTER_KEY`, `JWT_PUBLIC_KEY_PATH`, `INTERNAL_SERVICE_TOKEN`.

## 2. Security, JWT & Per-User Database Encryption (`app/security.py`, `app/repository.py`)
- [x] Verify `RS256` JWT locally with `jwt_public.pem`; extract `user_id = claims["sub"]` (never from the request body!).
- [x] Verify `X-Internal-Service-Token` on `/internal/*` using `hmac.compare_digest`.
- [x] **Per-user at-rest encryption on `cards_team.db`**:
  - Derive a per-user AES-256 key via `HKDF(algorithm=SHA256(), length=32, salt=user_id.encode(), info=b"cards_team_v1")` from `DB_MASTER_KEY`.
  - Encrypt sensitive payloads/records (player profile, faction, stats, owned cards list, and saved team) with `AESGCM` before storing them in SQLite (using **only parameterized** `?` queries).
- [x] **Secure Avatar Upload (`US-04`)**:
  - Limit streaming read to `2 * 1024 * 1024` bytes (`413 Payload Too Large` if exceeded).
  - Validate actual **magic bytes** (`\x89PNG\r\n\x1a\n` for PNG or `\xff\xd8\xff` for JPEG $\rightarrow$ `400`/`415` otherwise).
  - Save to `AVATARS_DIR/<uuid>.png|jpg` (never use the user-provided `filename`!).

## 3. Catalog, Collection & Team Validation (`app/catalog.py`, `app/service.py`)
- [x] Load [cards/catalog.json](../../../cards/catalog.json) on startup (20 collectible cards + 1 Boss `gabibbo` with `obtainable: false`, all indexed by `card_id`).
- [x] Exclude cards with `obtainable: false` (`gabibbo`) from both `US-06` starters and `US-12` reward drops, while keeping their details and image accessible on `/cards` and `/cards/{card_id}/image`.
- [x] Implement `initialize_player(user_id, username, faction)`:
  - Validate `faction` via `match faction: case "DX" | "SX": ...` (`409` if already initialized).
  - Draw **5 distinct random Level 1 cards**, create 5 `owned_cards` records with UUID `instance_id` (`obtained_via = "starter"`).
- [x] Implement team validation (`US-14`, `US-15`, `US-16`) using `match ... case` on rules:
  - Exactly `5` IDs, all distinct (no duplicates), all present in the user's collection (`403 CARD_NOT_OWNED` if they belong to someone else or do not exist; `422 INVALID_TEAM_SIZE` if `len != 5` with a clear message).
- [x] Implement `apply_reward(user_id, duel_id, outcome, reward_card_id)` with `match outcome`:
  - `"win"`: `total_encounters += 1`, `wins += 1`, if `reward_card_id` is in the catalog, add a new instance to `owned_cards` (`obtained_via = f"reward:{duel_id}"`).
  - `"loss"`: `total_encounters += 1`, `losses += 1`.
  - `"escaped"`: `total_encounters += 1`, `escapes += 1` (no reward).

## 4. Log Buffer & REST Endpoints (`app/log_buffer.py`, `app/routes.py`)
- [x] Record events in the local buffer (`PLAYER_INITIALIZED`, `AVATAR_UPDATED`, `TEAM_UPDATED`, `TEAM_REJECTED`, `REWARD_GRANTED`) and serve `GET /internal/logs`.
- [x] Implement all endpoints in [docs/openapi/cards_team.yaml](../../../docs/openapi/cards_team.yaml):
  - `GET /health`
  - `GET /cards`, `GET /cards/{card_id}`, `GET /cards/{card_id}/image`
  - `POST /player/initialize`, `GET /player/profile`, `PUT /player/avatar`, `GET /player/avatar`
  - `GET /collection`, `GET /team`, `PUT /team`, `PATCH /team/swap`, `POST /team/validate`
  - `GET /internal/players/{user_id}/battle-context`, `POST /internal/players/{user_id}/rewards`, `GET /internal/logs`

## 5. Verification & Testing
- [x] Unit tests in `src/backend/cards_team/tests/unit/`: 20-card catalog, team validation (5 cards, duplicates, unowned), avatar magic bytes, HKDF+AESGCM encryption/decryption, `apply_reward` with `match`.
- [x] Bruno component tests in `src/backend/cards_team/tests/component/` (`2xx` and `4xx` for every endpoint).
- [x] Run `./scripts/run_tests.sh service cards_team` and `./scripts/run_tests.sh security cards_team`.

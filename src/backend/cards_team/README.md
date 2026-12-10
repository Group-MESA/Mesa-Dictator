# Cards & Team Service (`src/backend/cards_team`)

**Owner**: Enrico Fiasco  
**Internal HTTPS Port**: `8003`  
**Dedicated Datastore**: `SQLite` (`db/cards_team.db`) encrypted at-rest per user (`HKDF-SHA256` + `AES-256-GCM`) + `avatars/` directory + `cards/catalog.json` & `cards/img/` (read-only).

---

## Responsibilities & User Stories
- **Official Catalog (`US-10`, `US-11`)**: `GET /cards` (`level`, `faction` filters), `GET /cards/{card_id}`, `GET /cards/{card_id}/image` (20 collectible cards + 1 Final Boss `gabibbo` with `obtainable: false`).
- **Onboarding & Profile (`US-03`, `US-06`, `US-08`)**: `POST /player/initialize` (faction choice `DX`/`SX` + 5 distinct random Lv.1 starter cards, excluding the Boss), `GET /player/profile`.
- **Secure Avatar (`US-04`)**: `PUT /player/avatar` and `GET /player/avatar` with streaming read max `2 MiB`, **magic bytes** verification (`PNG`/`JPEG`), and UUID-based filename storage on disk.
- **Collection & Team (`US-09`, `US-14`, `US-15`, `US-16`)**: `GET /collection`, `GET /team`, `PUT /team`, `PATCH /team/swap`, `POST /team/validate` (rules evaluated with `match ... case`: 5 distinct owned cards).
- **Internal endpoints protected by `X-Internal-Service-Token`**:
  - `GET /internal/players/{user_id}/battle-context` (for `duels`)
  - `POST /internal/players/{user_id}/rewards` (for `duels`, idempotent on `duel_id`, `US-12`)
  - `GET /internal/logs?since_id=0&limit=200` (for periodic `logger` pull)

---

## Environment Variables (`compose.yaml` + `secrets/backend.env`)
- `PORT` (default `8003`)
- `SQLITE_PATH` (default `/app/db/cards_team.db`)
- `CATALOG_PATH` (default `/app/cards/catalog.json`)
- `CARDS_IMG_DIR` (default `/app/cards/img`)
- `AVATARS_DIR` (default `/app/avatars`)
- `JWT_PUBLIC_KEY_PATH` (path to `jwt_public.pem`, required)
- `DB_MASTER_KEY` (32-byte base64url master key, required)
- `INTERNAL_SERVICE_TOKEN` (shared token for `/internal/*`, required)
- `TLS_CERT_PATH` / `TLS_KEY_PATH` (TLS certificate and key for Uvicorn HTTPS)

---

## Isolated Local Startup (HTTPS)
```bash
SQLITE_PATH="./src/backend/cards_team/db/cards_team.db" \
CATALOG_PATH="./cards/catalog.json" \
CARDS_IMG_DIR="./cards/img" \
AVATARS_DIR="./src/backend/cards_team/avatars" \
JWT_PUBLIC_KEY_PATH="./secrets/jwt_public.pem" \
DB_MASTER_KEY="<32-byte-base64url-key>" \
INTERNAL_SERVICE_TOKEN="<internal-token>" \
uv run --with-requirements src/backend/cards_team/requirements.txt \
  uvicorn src.backend.cards_team.app.main:app \
  --host 127.0.0.1 --port 8003 \
  --ssl-certfile ./secrets/cards_team.crt \
  --ssl-keyfile ./secrets/cards_team.key
```

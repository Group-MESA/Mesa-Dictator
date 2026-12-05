# Cards & Team Service (`src/backend/cards_team`)

**Owner**: Enrico Fiasco  
**Porta interna HTTPS**: `8003`  
**Datastore dedicato**: `SQLite` (`db/cards_team.db`) cifrato at-rest per utente (`HKDF-SHA256` + `AES-256-GCM`) + directory `avatars/` + `cards/catalog.json` & `cards/img/` (read-only).

---

## Responsabilità & User Stories
- **Catalogo ufficiale (`US-10`, `US-11`)**: `GET /cards` (filtri `level`, `faction`), `GET /cards/{card_id}`, `GET /cards/{card_id}/image` (20 carte collezionabili + 1 Boss Finale `gabibbo` con `obtainable: false`).
- **Onboarding & Profilo (`US-03`, `US-06`, `US-08`)**: `POST /player/initialize` (scelta fazione `DX`/`SX` + 5 carte starter Lv.1 casuali distinte, escluso il Boss), `GET /player/profile`.
- **Avatar sicuro (`US-04`)**: `PUT /player/avatar` e `GET /player/avatar` con lettura streaming max `2 MiB`, verifica **magic bytes** (`PNG`/`JPEG`) e salvataggio su disco con nome UUID.
- **Collezione & Team (`US-09`, `US-14`, `US-15`, `US-16`)**: `GET /collection`, `GET /team`, `PUT /team`, `PATCH /team/swap`, `POST /team/validate` (regole valutate con `match ... case`: 5 carte possedute distinte).
- **Endpoint interni protetti da `X-Internal-Service-Token`**:
  - `GET /internal/players/{user_id}/battle-context` (per `duels`)
  - `POST /internal/players/{user_id}/rewards` (per `duels`, idempotente su `duel_id`, `US-12`)
  - `GET /internal/logs?since_id=0&limit=200` (per il pull periodico di `logger`)

---

## Variabili d'Ambiente (`compose.yaml` + `secrets/backend.env`)
- `PORT` (default `8003`)
- `SQLITE_PATH` (default `/app/db/cards_team.db`)
- `CATALOG_PATH` (default `/app/cards/catalog.json`)
- `CARDS_IMG_DIR` (default `/app/cards/img`)
- `AVATARS_DIR` (default `/app/avatars`)
- `JWT_PUBLIC_KEY_PATH` (path a `jwt_public.pem`, obbligatoria)
- `DB_MASTER_KEY` (chiave master base64url 32 byte, obbligatoria)
- `INTERNAL_SERVICE_TOKEN` (token condiviso `/internal/*`, obbligatoria)
- `TLS_CERT_PATH` / `TLS_KEY_PATH` (certificato e chiave TLS per Uvicorn HTTPS)

---

## Avvio Locale Isolato (HTTPS)
```bash
SQLITE_PATH="./src/backend/cards_team/db/cards_team.db" \
CATALOG_PATH="./cards/catalog.json" \
CARDS_IMG_DIR="./cards/img" \
AVATARS_DIR="./src/backend/cards_team/avatars" \
JWT_PUBLIC_KEY_PATH="./secrets/jwt_public.pem" \
DB_MASTER_KEY="<chiave-base64url-32-byte>" \
INTERNAL_SERVICE_TOKEN="<token-interno>" \
uv run --with-requirements src/backend/cards_team/requirements.txt \
  uvicorn src.backend.cards_team.app.main:app \
  --host 127.0.0.1 --port 8003 \
  --ssl-certfile ./secrets/cards_team.crt \
  --ssl-keyfile ./secrets/cards_team.key
```

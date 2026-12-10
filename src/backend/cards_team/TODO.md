# TODO — Cards & Team Service (`src/backend/cards_team`)

**Owner**: Enrico Fiasco  
**Porta interna HTTPS**: `8003`  
**Datastore dedicato**: `SQLite` cifrato at-rest (`db/cards_team.db`) + directory `avatars/` + `cards/catalog.json` & `cards/img/` (read-only)  
**Riferimenti**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/cards_team.yaml](../../../docs/openapi/cards_team.yaml) · [cards/catalog.json](../../../cards/catalog.json)

---

## 1. Setup Infrastruttura & Dipendenze
- [x] Creare `requirements.txt` con versioni bloccate di [requirements-common.txt](../../../requirements-common.txt) (`fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `PyJWT[crypto]==2.15.1`, `cryptography==51.0.0`, `aiosqlite==0.22.1`, `python-multipart==0.0.34`).
- [x] Scrivere `Dockerfile` (`python:3.12.8-slim`, `USER appuser` UID `10001`) con Uvicorn HTTPS sulla porta `8003`.
- [x] Creare `app/config.py`: `SQLITE_PATH`, `CATALOG_PATH` (`./cards/catalog.json`), `CARDS_IMG_DIR` (`./cards/img`), `AVATARS_DIR` (`./avatars`), `DB_MASTER_KEY`, `JWT_PUBLIC_KEY_PATH`, `INTERNAL_SERVICE_TOKEN`.

## 2. Sicurezza, JWT & Cifratura Database per Utente (`app/security.py`, `app/repository.py`)
- [x] Verificare JWT `RS256` localmente con `jwt_public.pem`; estrarre `user_id = claims["sub"]` (mai dal body!).
- [x] Verificare `X-Internal-Service-Token` su `/internal/*` con `hmac.compare_digest`.
- [x] **Cifratura at-rest per utente su `cards_team.db`**:
  - Derivare una chiave AES-256 per utente tramite `HKDF(algorithm=SHA256(), length=32, salt=user_id.encode(), info=b"cards_team_v1")` da `DB_MASTER_KEY`.
  - Cifrare con `AESGCM` i payload/record sensibili (profilo player, fazione, stats, lista carte possedute e team salvato) prima di salvarli in SQLite (con query **solo parametrizzate** `?`).
- [x] **Upload Avatar sicuro (`US-04`)**:
  - Limitare la lettura streaming a `2 * 1024 * 1024` byte (`413 Payload Too Large` se superati).
  - Validare **magic bytes** reali (`\x89PNG\r\n\x1a\n` per PNG o `\xff\xd8\xff` per JPEG $\rightarrow$ `400`/`415` altrimenti).
  - Salvare in `AVATARS_DIR/<uuid>.png|jpg` (mai usare `filename` fornito dall'utente!).

## 3. Catalogo, Collezione & Validazione Team (`app/catalog.py`, `app/service.py`)
- [x] Caricare all'avvio [cards/catalog.json](../../../cards/catalog.json) (20 carte collezionabili + 1 Boss `gabibbo` con `obtainable: false`, tutte indicizzate per `card_id`).
- [x] Escludere le carte con `obtainable: false` (`gabibbo`) sia dagli starter `US-06` che dai drop reward `US-12`, mantenendone comunque visibili scheda e immagine su `/cards` e `/cards/{card_id}/image`.
- [x] Implementare `initialize_player(user_id, username, faction)`:
  - Validare `faction` via `match faction: case "DX" | "SX": ...` (`409` se già inizializzato).
  - Estrarre **5 carte casuali distinte di Livello 1**, creare 5 record `owned_cards` con `instance_id` UUID (`obtained_via = "starter"`).
- [x] Implementare validazione team (`US-14`, `US-15`, `US-16`) usando `match ... case` sulle regole:
  - Esattamente `5` ID, tutti distinti (nessun duplicato), tutti presenti nella collezione dell'utente (`403 CARD_NOT_OWNED` se appartengono ad altri o non esistono; `422 INVALID_TEAM_SIZE` se `len != 5` con messaggio chiaro).
- [x] Implementare `apply_reward(user_id, duel_id, outcome, reward_card_id)` con `match outcome`:
  - `"win"`: `total_encounters += 1`, `wins += 1`, se `reward_card_id` presente in catalogo aggiunge nuova istanza a `owned_cards` (`obtained_via = f"reward:{duel_id}"`).
  - `"loss"`: `total_encounters += 1`, `losses += 1`.
  - `"escaped"`: `total_encounters += 1`, `escapes += 1` (senza reward).

## 4. Log Buffer & Endpoint REST (`app/log_buffer.py`, `app/routes.py`)
- [x] Registrare eventi nel buffer locale (`PLAYER_INITIALIZED`, `AVATAR_UPDATED`, `TEAM_UPDATED`, `TEAM_REJECTED`, `REWARD_GRANTED`) e servire `GET /internal/logs`.
- [x] Implementare tutti gli endpoint in [docs/openapi/cards_team.yaml](../../../docs/openapi/cards_team.yaml):
  - `GET /health`
  - `GET /cards`, `GET /cards/{card_id}`, `GET /cards/{card_id}/image`
  - `POST /player/initialize`, `GET /player/profile`, `PUT /player/avatar`, `GET /player/avatar`
  - `GET /collection`, `GET /team`, `PUT /team`, `PATCH /team/swap`, `POST /team/validate`
  - `GET /internal/players/{user_id}/battle-context`, `POST /internal/players/{user_id}/rewards`, `GET /internal/logs`

## 5. Verifica & Testing
- [x] Unit test in `src/backend/cards_team/tests/unit/`: catalogo 20 carte, validazione team (5 carte, duplicati, non possedute), magic bytes avatar, cifratura/decifratura HKDF+AESGCM, `apply_reward` con `match`.
- [x] Bruno component tests in `src/backend/cards_team/tests/component/` (`2xx` e `4xx` per ogni endpoint).
- [x] Eseguire `./scripts/run_tests.sh service cards_team` e `./scripts/run_tests.sh security cards_team`.

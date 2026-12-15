# Cards & Team Microservice — Internal Architecture

**Service**: `cards_team` (`src/backend/cards_team`)  
**Owner**: Enrico Fiasco  
**Protocol & Port**: Internal HTTPS (`:8003`, self-signed TLS 1.2+)  
**Runtime**: Python 3.12 · FastAPI `0.165.1` (`telemetry` disabled) · Uvicorn `0.55.0` (`uvloop` + `httptools`, `--no-access-log`) · Non-root container (`USER appuser`)  
**Dedicated Datastore**: Per-user encrypted SQLite (`db/cards_team.db`, WAL mode) + local avatar filesystem (`avatars/`) + read-only card catalog (`cards/catalog.json` & `cards/img/`)

---

## 1. Architectural Overview

`cards_team` is the authoritative microservice for the Monster Tamers card catalog, player onboarding, profile statistics, player avatars, card collections, and 5-card battle team management. In the system's acyclic dependency graph:

- **Inbound callers**:
  - `gateway` (`:8443`) forwards public catalog reads (`/cards*`) and JWT-authenticated player, collection, and team endpoints.
  - `duels` (`:8004`) calls `/internal/players/{user_id}/battle-context` before starting an encounter and `/internal/players/{user_id}/rewards` when an encounter finishes.
  - `logger` (`:8005`) periodically pulls audit events via `GET /internal/logs`.
- **Outbound dependencies**: **None** (`cards_team` is a leaf microservice with zero network calls to other services and zero shared databases).

![Cards & Team Internal Architecture](./architecture.svg)

---

## 2. Internal Module Breakdown

All application code lives under `src/backend/cards_team/app/` with a clean layered separation between HTTP transport, security, domain rules, persistence, and observability:

| Module | Responsibility |
| --- | --- |
| `app/main.py` | FastAPI factory (`create_app`), async lifespan wiring (`Settings`, RSA PEM preload, `CardCatalog`, `AuditLogBuffer`, `CardsTeamRepository`, `CardsTeamService`), `X-Request-ID` & security-header HTTP middleware, and unified `ErrorResponse` exception handlers (including Pydantic input sanitization). |
| `app/config.py` | Strict environment loader (`load_settings`) producing a frozen Pydantic `Settings` model (`extra="forbid"`), base64url/raw `DB_MASTER_KEY` decoding (`decode_master_key`), and startup path validation. |
| `app/routes.py` | REST router exposing `/health`, public catalog endpoints with RAM JSON/JPEG caches, JWT-protected player/collection/team routes, and `X-Internal-Service-Token`-protected `/internal/*` routes. |
| `app/schemas.py` | Strict Pydantic v2 request/response DTOs (`extra="forbid"`, `str_strip_whitespace=True`) synchronized with `docs/openapi/cards_team.yaml`. |
| `app/security.py` | `AppError` domain exception, cached RS256 JWT verification (`require_authenticated_user`), constant-time internal token validation (`require_internal_token`), cached `HKDF-SHA256` key derivation + `AES-256-GCM` JSON encryption/decryption, and streaming avatar magic-bytes validation. |
| `app/catalog.py` | Immutable in-memory `CardCatalog`, `CatalogCard`, and `PassiveSkill` dataclasses parsed from `catalog.json` using structural `match ... case`, with `O(1)` lookup, filtering, and traversal-safe image path resolution. |
| `app/service.py` | `CardsTeamService` domain orchestration: CSPRNG starter draw, profile/collection enrichment, `match ... case` team rule evaluation (`evaluate_team_rules`), atomic 1-for-1 team swaps, battle-context validation, and duel reward validation/recording. |
| `app/repository.py` | `CardsTeamRepository` managing encrypted SQLite persistence in WAL mode (single write connection serialized by `asyncio.Lock` + 4-connection read-only pool) and UUID-named avatar storage on disk. |
| `app/log_buffer.py` | `AuditLogBuffer`: thread-safe bounded `collections.deque` ring buffer with monotonically increasing `event_id` cursors for `logger` pulls. |

---

## 3. HTTP Middleware, Error Contract & FastAPI Compatibility

- **Telemetry Fix**: `FastAPI(..., telemetry={"tracing": False, "metrics": False, "logs": False})` is explicitly configured to avoid the `fastapi==0.165.1` / `opentelemetry-api==1.46.0` compatibility crash without changing pinned versions.
- **Request Correlation**: Every request resolves a sanitized `X-Request-ID` (1–128 chars, CR/LF stripped/rejected) or generates a UUIDv4, stores it on `request.state.request_id`, echoes it on every response, and attaches it to audit log events.
- **Security Headers**: Middleware injects `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Cache-Control: no-store` on dynamic responses (while catalog endpoints explicitly set `Cache-Control: public, max-age=3600` before middleware; note error responses always receive `no-store`).
- **Unified Error Envelope**: `AppError`, `RequestValidationError` (`422`), `StarletteHTTPException` (mapped via `match exc.status_code`), and unexpected `500` exceptions all serialize to `{"error": {"code", "message", "details", "request_id"}}`. `_sanitize_validation_errors` strips raw input payloads from Pydantic error dicts using `match ... case` so sensitive values are never echoed back.

---

## 4. Static Catalog & In-Memory RAM Caching

`CardCatalog.from_file()` loads `cards/catalog.json` (version `1.0.0`, 21 cards total: **10 Lv.1**, **6 Lv.2**, **4 Lv.3** collectible cards, plus **1 Lv.4 Final Boss** `gabibbo` with `is_boss=True, obtainable=False`) once during lifespan startup:

1. **Strict Parsing**: `_parse_card()` and `_parse_passive()` validate every field and enforce valid factions (`"DX" | "SX"`), levels (`1..4`), non-boolean integer stats, and unique `card_id`s using Python 3.12 `match ... case`. Any schema error fails fast with `ConfigurationError`.
2. **Traversal-Safe Asset Lookup**: `CardCatalog.resolve_image_path(card_id)` resolves `(images_dir / card.image_file).resolve()` and verifies both `candidate.is_relative_to(self._images_dir)` and `candidate.is_file()`.
3. **Two-Tier Route RAM Caching (`routes.py`)**:
   - **Pre-serialized JSON Cache**:
     - `GET /cards?level=&faction=` caches UTF-8 JSON bytes in `app.state.catalog_json_cache` keyed by `(level, faction)`.
     - `GET /cards/{card_id}` caches UTF-8 JSON bytes in `app.state.card_detail_json_cache` keyed by `card_id`.
     - Cache hits return `Response(content=cached_bytes, media_type="application/json")` directly, skipping Pydantic re-serialization on every request.
   - **LRU Artwork Bytes Cache**:
     - `GET /cards/{card_id}/image` reads JPEG bytes through `@lru_cache(maxsize=64)` (`_read_card_image_bytes(image_path)`), keeping all 21 card artworks (~1.8 MiB total) resident in RAM for zero-disk-I/O serving.

---

## 5. Security, Authentication & Per-User Cryptography

### 5.1 Zero-Trust User Identity (Cached RS256 JWT)
- `require_authenticated_user` requires an `Authorization: Bearer <token>` header.
- The RSA public key PEM is read once from `JWT_PUBLIC_KEY_PATH` into `app.state.jwt_public_key_pem`, and parsed into a `cryptography` key object cached via `@lru_cache(maxsize=16)` (`_load_public_key_object`) to avoid PEM parsing overhead per request.
- `decode_access_jwt` enforces algorithm `["RS256"]`, mandatory claims `["sub", "exp", "iat"]`, and matches `{"sub": str(sub), "token_type": "access", **rest}` via `match ... case`. The authenticated `user_id` is taken exclusively from `claims["sub"]` (never from client-supplied headers or body fields).

### 5.2 Service-to-Service Guard (`/internal/*`)
- `require_internal_token` validates the `X-Internal-Service-Token` header against `Settings.internal_service_token` using constant-time `hmac.compare_digest` (`403 INVALID_INTERNAL_TOKEN` on failure).

### 5.3 Per-User Encryption at Rest (`HKDF-SHA256` + `AES-256-GCM`)
- Every sensitive database row is encrypted with a per-user 256-bit AES key derived from `DB_MASTER_KEY` using `HKDF-SHA256`:
  - **Salt**: `user_id.encode("utf-8")`
  - **Info**: `b"cards_team_v1"`
  - **Cache**: `@lru_cache(maxsize=4096)` (`_derive_user_key_cached`) eliminates repeated HKDF derivations for active players while preserving per-user cryptographic isolation.
- `encrypt_json_for_user` generates a fresh 12-byte (96-bit) cryptographically random nonce (`os.urandom(12)`), serializes canonical JSON (`sort_keys=True, separators=(",", ":")`), and encrypts it with `AESGCM(user_key)` plus structured **Additional Authenticated Data (AAD)**:
  ```text
  cards_team:<table>:<user_id>:<record_id>
  ```
- Binding table name, `user_id`, and primary record key into AAD prevents ciphertext transplantation across tables, rows, or users. Any authentication tag mismatch (`InvalidTag`) raises `500 DATA_INTEGRITY_ERROR`.

---

## 6. Onboarding & Faction Initialization (`POST /player/initialize`)

1. Validates `payload` via `match ... case` ensuring `faction` is `"DX"` or `"SX"` (`422 INVALID_FACTION` otherwise).
2. Queries `CardCatalog.list_cards(level=1, only_obtainable=True)` (10 obtainable Lv.1 cards, excluding bosses).
3. Draws **5 distinct starter cards** without replacement using `secrets.SystemRandom().sample(...)` (CSPRNG).
4. Executes `CardsTeamRepository.initialize_player_atomic(...)` under `_write_lock`:
   - Rejects re-initialization with `409 ALREADY_INITIALIZED` if `existing["initialized"] is True`.
   - Preserves any avatar metadata if the player uploaded an avatar before completing onboarding.
   - Atomically upserts the encrypted `players` row and inserts 5 encrypted `owned_cards` rows (`obtained_via = "starter"`, fresh UUIDv4 `instance_id` per card) in a single SQLite transaction, rolling back completely on error.
5. Emits a `PLAYER_INITIALIZED` audit event and returns `201 Created` with the enriched starter cards.

---

## 7. Avatar Upload Validation & Filesystem Lifecycle (`PUT` / `GET /player/avatar`)

Avatar uploads follow defense-in-depth validation and atomic disk/DB coordination:

1. **Chunked Streaming & Size Cap (`security.read_and_validate_avatar`)**:
   - Reads the `UploadFile` in `64 KiB` chunks (`AVATAR_READ_CHUNK_SIZE`) and aborts immediately with `413 AVATAR_TOO_LARGE` as soon as cumulative bytes exceed `AVATAR_MAX_BYTES` (default `2 MiB`, configurable between `1 KiB` and `10 MiB`), preventing memory exhaustion.
   - Always closes the `UploadFile` in a `finally` block.
2. **Magic-Bytes Inspection (`detect_avatar_image_format`)**:
   - Ignores client-supplied `Content-Type` and filename extensions.
   - Inspects leading magic bytes via `match ... case`:
     - PNG (`\x89PNG\r\n\x1a\n`) -> `("image/png", ".png")`
     - JPEG (`\xff\xd8\xff`) -> `("image/jpeg", ".jpg")`
     - Empty or unrecognized bytes -> `400 INVALID_AVATAR_IMAGE`.
3. **Safe Disk Storage & Rollback (`repository.save_avatar`)**:
   - Generates a random filename `<uuid4><extension>` under `AVATARS_DIR` and enforces `target_path.is_relative_to(avatars_root)`.
   - Writes the file, then updates the encrypted `players` row under `_write_lock`.
   - If the SQLite commit fails, the transaction rolls back **and** the newly written file is unlinked (`missing_ok=True`).
   - Once the commit succeeds, any superseded previous avatar file is safely unlinked (also guarded by `is_relative_to`).
4. **Download (`GET /player/avatar`)**:
   - Decrypts `players`, validates `avatar_content_type` in `("image/png", "image/jpeg")`, resolves the file through `resolve_avatar_path()` (blocking traversal), and streams it via `FileResponse`.

---

## 8. Collection & Team Validation Rules

- **`GET /collection`**: Decrypts all rows in `owned_cards` for the user ordered by `(created_at ASC, rowid ASC)` and enriches each instance with live stats, `image_url`, and passive skills from `CardCatalog`.
- **Canonical Team Rules (`evaluate_team_rules`)**:
  Evaluates a candidate list of `card_instance_ids` against the player's owned `instance_id` set using a single deterministic `match ... case` dispatch (highest-severity failure first):
  1. **Ownership**: Any ID not in `owned_instance_ids` -> `403 CARD_NOT_OWNED`.
  2. **Uniqueness**: Duplicate `instance_id` present -> `422 DUPLICATE_CARD_IN_TEAM`.
  3. **Exact Size**: `len(candidate_ids) != 5` (`REQUIRED_TEAM_SIZE`) -> `422 INVALID_TEAM_SIZE`.
  4. Otherwise -> `valid = True`.
- **Team Endpoints**:
  - `GET /team`: Returns the saved team alongside its live validation status (`valid`, `reason`, enriched `cards`).
  - `POST /team/validate`: Dry-run check returning `TeamValidationResponse(valid, reason, code)` without modifying storage.
  - `PUT /team`: Requires an initialized player (`422 PLAYER_NOT_INITIALIZED`), validates via `evaluate_team_rules` (logging `TEAM_REJECTED` at `WARNING` on failure), persists encrypted `teams` row, and logs `TEAM_UPDATED`.
  - `PATCH /team/swap`: Atomically swaps one card (`remove_instance_id` -> `add_instance_id`) preserving its slot index in the 5-card list. Evaluates `{add_owned, same_card, remove_in_team, add_already_in_team}` via `match ... case` (`403 CARD_NOT_OWNED`, `422 INVALID_SWAP`, `422 CARD_NOT_IN_TEAM`, `422 CARD_ALREADY_IN_TEAM`), re-verifies with `evaluate_team_rules`, saves, and logs `TEAM_UPDATED`.

---

## 9. Internal Duels Integration & Idempotent Reward Granting

### 9.1 Battle Context (`GET /internal/players/{user_id}/battle-context`)
Called by `duels` at duel creation time. Verifies that the player exists, is initialized with a valid faction (`DX` or `SX`), has a saved team (`422 TEAM_NOT_CONFIGURED` if absent), and that all 5 team cards still pass `evaluate_team_rules`. Returns the player's `faction` and 5 fully enriched `OwnedCardItem` entries.

### 9.2 Idempotent Reward Granting (`POST /internal/players/{user_id}/rewards`)
Called by `duels` when an encounter terminates (`win`, `loss`, or `escaped`):

1. **Payload & Card Eligibility Validation (`service.apply_reward`)**:
   - Uses `match ... case` to enforce:
     - `outcome == "win"` with `reward_card_id = None` -> valid (stat update only).
     - `outcome == "win"` with `reward_card_id = str` -> card must exist in `CardCatalog`, have `obtainable == True`, and `is_boss == False` (`422 INVALID_REWARD_CARD` blocks `gabibbo` or unknown IDs).
     - `outcome in ("loss", "escaped")` with `reward_card_id = None` -> valid.
     - `outcome in ("loss", "escaped")` with non-null `reward_card_id` -> rejected with `422 REWARD_NOT_ALLOWED_FOR_OUTCOME`.
2. **Atomic Idempotency (`repository.apply_reward_atomic`)**:
   - Runs inside `_write_lock`. Verifies the player is initialized (`404 PLAYER_NOT_INITIALIZED`).
   - Checks `processed_rewards` by primary key `duel_id`:
     - If already present for a **different** `user_id` -> raises `409 DUEL_ID_CONFLICT`.
     - If already present for the **same** `user_id` -> decrypts the stored receipt, loads the previously granted reward card (if any), and returns `already_processed=True` without mutating stats, granting duplicate cards, or emitting a duplicate audit log.
   - On first processing:
     - Increments `stats.total_encounters` and the matching counter (`wins`, `losses`, or `escapes`) via `match outcome`.
     - In a single SQLite transaction, updates `players`, optionally inserts the new `owned_cards` row (`obtained_via = f"reward:{duel_id}"`), and inserts the `processed_rewards` receipt. Rolls back completely on failure.
   - Emits a `REWARD_GRANTED` audit event only when `already_processed` is `False`.

---

## 10. Encrypted SQLite Schema & Read/Write Concurrency Model

`CardsTeamRepository` optimizes SQLite (`aiosqlite`) for concurrent async workloads while preserving strict write atomicity:

### 10.1 Connection Architecture
- **Write Connection (`self._conn`)**: Single persistent connection guarded by `self._write_lock = asyncio.Lock()` so multi-statement atomic transactions (`initialize_player_atomic`, `save_avatar`, `apply_reward_atomic`) never interleave or contend with `SQLITE_BUSY`.
  - Pragmas: `journal_mode = WAL`, `synchronous = NORMAL`, `foreign_keys = ON`, `busy_timeout = 5000`, `temp_store = MEMORY`, `cache_size = -16000` (16 MiB page cache).
- **Read Pool (`self._read_pool`)**: For file-backed databases, `initialize()` opens **4 dedicated read-only connections** (`read_pool_size = 4`) stored in an `asyncio.Queue`, allowing concurrent `GET` reads (`get_player`, `list_owned_cards`, `get_team`, `ping`) to execute in parallel with each other and alongside WAL writes without waiting on `_write_lock`.
  - Pragmas per read connection: `query_only = ON`, `busy_timeout = 5000`, `temp_store = MEMORY`, `cache_size = -8000` (8 MiB page cache).
  - For `:memory:` test databases, `_read_conn()` transparently falls back to the primary connection, and internal read-modify-write paths pass `conn=conn` to read their own uncommitted transaction state safely.

### 10.2 Encrypted Table Schema & AAD Binding

| Table | Primary Key / Indexes | Plaintext Columns | Encrypted Payload (`nonce` + `ciphertext`) | AES-GCM AAD |
| --- | --- | --- | --- | --- |
| `players` | `user_id` PK | `user_id`, `updated_at` | `username`, `initialized`, `faction`, avatar metadata, `stats`, timestamps | `cards_team:players:<user_id>:<user_id>` |
| `owned_cards` | `instance_id` PK; `idx_owned_cards_user_id(user_id, created_at)` | `instance_id`, `user_id` (FK CASCADE), `created_at` | `instance_id`, `card_id`, `obtained_via`, `obtained_at` | `cards_team:owned_cards:<user_id>:<instance_id>` |
| `teams` | `user_id` PK | `user_id` (FK CASCADE), `updated_at` | `card_instance_ids` (ordered list of 5 UUIDs), `updated_at` | `cards_team:teams:<user_id>:<user_id>` |
| `processed_rewards` | `duel_id` PK; `idx_processed_rewards_user_id(user_id)` | `duel_id`, `user_id` (FK CASCADE), `created_at` | `duel_id`, `outcome`, `reward_instance_id`, `reward_card_id`, `processed_at` | `cards_team:processed_rewards:<user_id>:<duel_id>` |

---

## 11. Audit Logging (`AuditLogBuffer` & `GET /internal/logs`)

Following the project's **pull-only logging invariant**, `cards_team` never pushes logs to `logger`. Instead:

- `AuditLogBuffer` maintains a bounded `collections.deque(maxlen=LOG_BUFFER_MAX_EVENTS)` (default `1000`, configurable `1..10000`) protected by a `threading.Lock` with monotonically increasing integer `event_id`s.
- **Emitted audit event types**:
  - `PLAYER_INITIALIZED` (`INFO`) — faction and drawn `starter_card_ids`.
  - `AVATAR_UPDATED` (`INFO`) — verified `content_type` and `size_bytes`.
  - `TEAM_UPDATED` (`INFO`) — saved `card_ids` or swapped `removed_instance_id` / `added_instance_id`.
  - `TEAM_REJECTED` (`WARNING`) — validation error `code` and `requested_size`.
  - `REWARD_GRANTED` (`INFO`) — `duel_id`, `outcome`, and `reward_card_id` (only on first non-duplicate processing).
- `GET /internal/logs?since_id=0&limit=200` (max `limit=500`, protected by `X-Internal-Service-Token`) calls `read_since()` and returns `{next_cursor, events}` for incremental polling by `logger`.

---

## 12. Configuration Summary

| Environment Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `SQLITE_PATH` | No | `/app/db/cards_team.db` | Path to the encrypted SQLite database file. |
| `CATALOG_PATH` | No | `/app/cards/catalog.json` | Path to the read-only card catalog JSON. |
| `CARDS_IMG_DIR` | No | `/app/cards/img` | Directory containing static card JPEG artwork. |
| `AVATARS_DIR` | No | `/app/avatars` | Writable directory for UUID-named user avatars. |
| `JWT_PUBLIC_KEY_PATH` | **Yes** | — | Path to the RSA public key PEM (`RS256`). |
| `DB_MASTER_KEY` | **Yes** | — | Master secret (base64url >=32B or raw >=16B) for `HKDF-SHA256`. |
| `INTERNAL_SERVICE_TOKEN` | **Yes** | — | Shared secret for `/internal/*` endpoints. |
| `AVATAR_MAX_BYTES` | No | `2097152` (2 MiB) | Max avatar upload size (`1024..10485760`). |
| `LOG_BUFFER_MAX_EVENTS` | No | `1000` | Ring buffer capacity for `AuditLogBuffer` (`1..10000`). |
| `PORT` / `TLS_CERT_PATH` / `TLS_KEY_PATH` | No | `8003` / `/app/secrets/cards_team.{crt,key}` | Uvicorn HTTPS listener and TLS certificate files. |

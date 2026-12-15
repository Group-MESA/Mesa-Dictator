# Duels Microservice — Internal Architecture

**Service**: `duels` (`src/backend/duels`)  
**Owner**: Enrico Fiasco  
**Runtime**: Python 3.12, FastAPI `0.165.1`, Uvicorn (`uvloop` + `httptools`), internal HTTPS on `:8004`, non-root container (`appuser`, UID `10001`)  
**Dedicated Datastores**: `duels-redis:6379` (Redis 7.4 AOF `everysec`) + `duels.db` (SQLite WAL, encrypted at rest per user)  
**Covered Requirements**: `US-12` (stage replayability for card drops), `US-17` (8-stage linear campaign & Final Boss Gabibbo), `US-18`–`US-22` (combat FSM, faction bonus, charisma, passives, guaranteed escape), `US-23`–`US-24` (duel history & audit events), `US-25` (crash-safe duel recovery)

---

## 1. Architectural Overview

The `duels` microservice is the authoritative combat, campaign progression, and match-history engine of **Monster Tamers**. It sits strictly inside the backend acyclic dependency graph (`mesa_backend_net`):

- **Inbound callers**:
  - `gateway:8443` proxies authenticated player traffic over internal HTTPS (`RS256` Bearer JWT + `X-Request-ID`).
  - `logger:8005` periodically pulls structured audit events from `GET /internal/logs` using `X-Internal-Service-Token` (pull-only; `duels` never pushes to `logger`).
- **Outbound dependencies**:
  - `cards_team:8003` over CA-verified HTTPS (`CardsTeamClient`) to validate a player's 5-card team at duel start and persist match outcomes/rewards at duel completion.
  - Dedicated `duels-redis:6379` and local SQLite `duels.db` (no shared database with any other microservice).

![Duels Internal Architecture](./architecture.svg)

---

## 2. Internal Module Breakdown (`src/backend/duels/app/`)

| Module | Primary Symbols | Responsibility |
| --- | --- | --- |
| `main.py` | `create_app`, `lifespan`, `app` | FastAPI factory with `telemetry={"tracing": False, "metrics": False, "logs": False}` (avoids the `fastapi==0.165.1` / `opentelemetry-api` mismatch), resource initialization/teardown, HTTP security-header middleware, `X-Request-ID` propagation, and uniform JSON exception handlers. |
| `config.py` | `Settings`, `load_settings`, `decode_master_key`, `validate_https_url` | Strict Pydantic v2 (`extra="forbid"`, `frozen=True`) environment configuration loader; validates `https://` for `CARDS_TEAM_URL`, decodes base64/UTF-8 `DB_MASTER_KEY` ($\ge 16$ bytes), and checks certificate/key/catalog files on disk. |
| `routes.py` | `router` | Thin async FastAPI route layer binding JWT/internal-token dependencies, query/path validation, and delegating to `DuelsService`, `DuelsRepository`, and `AuditLogBuffer`. |
| `service.py` | `DuelsService`, `_to_snapshot`, `_build_history_record` | Application orchestration layer: per-user `asyncio.Lock` concurrency control, stage-unlock and single-active-duel enforcement, 3+2 deployment verification, reward rolling, stage unlocking, history materialization, and audit event recording. |
| `fsm.py` | `build_initial_duel_state`, `apply_duel_action`, `_execute_ai_turn`, `_auto_promote_enemy_reserves`, `_finish_round_after_ai` | Pure in-memory Finite State Machine (`Setup` $\rightarrow$ `PlayerTurn` $\leftrightarrow$ `WaitReplacement` $\rightarrow$ `GameOver`) using Python 3.12 structural `match ... case` dispatch, deterministic enemy AI, and automatic enemy reserve promotion. |
| `combat.py` | `recalculate_board_stats`, `calculate_damage`, `apply_end_of_turn_passives` | Pure combat mathematics: board-wide Charisma aggregation, homogeneous Faction Bonus (`DX`/`SX`), aura and conditional low-HP passives, damage calculation, and end-of-turn heal/drain passives. |
| `campaigns.py` | `CampaignStage`, `CAMPAIGN_STAGES`, `get_stage`, `roll_reward_card` | Canonical definition of the 8 linear campaign stages (`stage_1`..`stage_8`), drop-rate tables, `ESCAPE_PROBABILITY = 1.0`, and CSPRNG (`secrets.SystemRandom`) reward rolling. |
| `catalog.py` | `CardCatalog`, `CatalogCard`, `PassiveSkill` | Validated in-memory loader for `cards/catalog.json` (20 collectible cards + unobtainable Boss `gabibbo`), using `match ... case` schema parsing and level-filtered collectible pools. |
| `schemas.py` | `DuelStateSnapshot`, `CardBattleState`, `StartDuelRequest`, `DuelActionRequest`, `EncountersListResponse`, `DuelHistory*`, `InternalLogsResponse`, `ErrorResponse` | Strict Pydantic v2 request/response contracts (`extra="forbid"`, `str_strip_whitespace=True`). |
| `security.py` | `decode_access_jwt`, `require_authenticated_user`, `require_internal_token`, `derive_user_key`, `encrypt_json_for_user`, `decrypt_json_for_user`, `AppError` | Zero-trust `RS256` JWT verification (cached public key), constant-time internal token check, `@lru_cache`-backed `HKDF-SHA256` key derivation, and `AES-256-GCM` authenticated encryption with AAD. |
| `repository.py` | `DuelsRepository`, `AsyncRedisStore`, `RedisStoreProtocol` | Crash-safe dual persistence across `duels-redis` (atomic `MSET`) and SQLite WAL (`1` serialized writer + `4` `query_only` readers), automatic Redis self-healing from SQLite checkpoints, and atomic finalization transactions. |
| `cards_client.py` | `CardsTeamClient`, `CardsTeamClientProtocol` | CA-verified async HTTPS client (`httpx.AsyncClient`) calling `cards_team:8003` internal endpoints with `X-Internal-Service-Token` and `match`-based status/error translation. |
| `log_buffer.py` | `AuditLogBuffer` | Thread-safe bounded ring buffer (`collections.deque(maxlen=1000)`) with monotonic `event_id` cursors for `logger` polling. |

---

## 3. HTTP API Surface & Middleware

All responses pass through `request_context_and_security_headers` in `main.py`, which attaches:
- `X-Request-ID` (validated caller header up to 128 chars without CRLF, or newly generated UUIDv4),
- `Strict-Transport-Security: max-age=31536000; includeSubDomains`,
- `X-Content-Type-Options: nosniff`,
- `X-Frame-Options: DENY`,
- `Cache-Control: no-store`.

All application errors (`AppError`), FastAPI validation failures (`422`), HTTP exceptions (mapped via `match exc.status_code`), and unhandled exceptions (`500`) serialize to the uniform `ErrorResponse` envelope `{ "error": { "code", "message", "details", "request_id" } }`.

| Method & Path | Auth | Status | Purpose |
| --- | --- | --- | --- |
| `GET /health` | None | `200` | Pings both SQLite (`SELECT 1` via read pool) and Redis (`PING`); returns `"ok"` if both succeed, `"degraded"` otherwise, plus `stages_count: 8`. |
| `GET /encounters` | RS256 JWT | `200` | Lists all 8 campaign stages with `unlocked`, `completed`, `repeatable: true`, `escape_probability: 1.0`, drop rates, and 5 enemy card previews. |
| `POST /duels` | RS256 JWT | `201` | Starts a new duel with 3 active + 2 reserve card `instance_id`s from the player's validated `cards_team` roster. |
| `GET /duels/active` | RS256 JWT | `200` / `404` | Returns the player's current active duel (`DuelStateSnapshot`), automatically recovering from SQLite if Redis is empty or restarted (`US-25`). |
| `GET /duels/history` | RS256 JWT | `200` | Returns completed duels for the player ordered newest-first, bounded by `limit` (`default=50`, `1 <= limit <= 200`). |
| `GET /duels/history/{duel_id}` | RS256 JWT | `200` / `403` / `404` | Returns full completed duel details including final board cards and complete `combat_log`. |
| `GET /duels/{duel_id}` | RS256 JWT | `200` / `403` / `404` | Resolves a duel by ID across Redis, SQLite checkpoint, or SQLite history and returns its `DuelStateSnapshot`. |
| `POST /duels/{duel_id}/action` | RS256 JWT | `200` / `403` / `404` / `409` / `422` | Submits an FSM action (`ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, or `ESCAPE`) and returns the updated `DuelStateSnapshot`. |
| `GET /internal/logs` | Internal Token | `200` / `403` | Cursor-based audit event batch (`since_id >= 0`, `1 <= limit <= 500`) polled by `logger:8005`. |

> **Route Registration Order**: In `routes.py`, static routes (`/duels/active`, `/duels/history`, `/duels/history/{duel_id}`) are intentionally registered **before** `/duels/{duel_id}` so FastAPI never attempts to parse `"active"` or `"history"` as a `UUID` path parameter.

---

## 4. Eight-Stage Linear Campaign & Final Boss Gabibbo

Campaign stages are statically defined in `campaigns.py` (`CAMPAIGN_STAGES`) and cross-checked against `cards/catalog.json` via `CardCatalog`:

| Stage | Encounter ID | Name | Difficulty | Enemy Team (Slots 0–2 Active, 3–4 Reserve) | Drop Rates (Lv.1 / Lv.2 / Lv.3) |
| :---: | --- | --- | :---: | --- | :---: |
| 1 | `stage_1` | Pattuglia di Confine | `easy` | `ceausescu`, `mengistu`, `salazar` \| `duvalier`, `milosevic` | 90% / 10% / 0% |
| 2 | `stage_2` | Guarnigione Costiera | `easy` | `pinochet`, `marcos`, `mobutu` \| `gheddafi`, `tito` | 80% / 20% / 0% |
| 3 | `stage_3` | Avamposto Interno | `easy` | `pinochet`, `marcos`, `ceausescu` \| `duvalier`, `idi_amin` | 70% / 30% / 0% |
| 4 | `stage_4` | Linea del Fronte | `medium` | `tito`, `gheddafi`, `salazar` \| `franco`, `pol_pot` | 50% / 45% / 5% |
| 5 | `stage_5` | Comando Regionale | `medium` | `pinochet`, `tito`, `castro` \| `kim_il_sung`, `saddam_hussein` | 35% / 55% / 10% |
| 6 | `stage_6` | Stato Maggiore | `hard` | `salazar`, `franco`, `idi_amin` \| `saddam_hussein`, `mussolini` | 20% / 55% / 25% |
| 7 | `stage_7` | Guardia Scelta | `hard` | `castro`, `pol_pot`, `kim_il_sung` \| `stalin`, `hitler` | 10% / 50% / 40% |
| 8 | `stage_8` | **BOSS FINALE: Il Gabibbo Supremo** | `boss` | **`gabibbo`**, `hitler`, `mussolini` \| `stalin`, `mao_zedong` | 0% / 35% / 65% |

### Progression, Replayability & Reward Rolling
- **Linear Unlocking**: New players default to `highest_unlocked_stage = 1`, `completed_stages = []`. Attempting a stage with `stage_number > highest_unlocked_stage` returns `403 ENCOUNTER_LOCKED`.
- **Stage Advancement**: Winning stage $N$ adds $N$ to `completed_stages`; if $N == \text{highest\_unlocked\_stage}$ and $N < 8$, `highest_unlocked_stage` advances to $N + 1$ and `unlocked_stage = N + 1` is reported in the final snapshot and history record.
- **Free Replayability (`US-12`)**: Every unlocked stage (`stage_number <= highest_unlocked_stage`) remains freely repeatable (`repeatable: true`) to farm additional reward cards from its drop table.
- **CSPRNG Reward Selection**: `roll_reward_card` uses `secrets.SystemRandom()` to sample level 1, 2, or 3 according to `reward_drop_rates`, then picks uniformly from `catalog.obtainable_by_level(level)` — filtering strictly for `card.obtainable and not card.is_boss`.
- **Final Boss Gabibbo (`gabibbo`)**: Level 4 boss card with `is_boss: true`, `obtainable: false`, faction `DX`, base stats `ATK 225 / DEF 210 / HP 240 / Charisma 25%` ($\approx 2.5\times$ Lv.3 stats), and end-of-turn drain passive `SPLASH_SUPREMO`. It can never be rolled as a player reward.

---

## 5. Combat Mathematics & Passive Skills (`combat.py`)

`recalculate_board_stats(state)` recomputes effective stats for both sides after initialization, every attack, every swap, every replacement, every enemy auto-promotion, and every end-of-turn passive resolution.

### 5.1 Side Bonuses & Effective Stats
For each side, consider the set of living cards currently on the active board: $A = \{c \in \text{active} \mid c.\text{alive}\}$.

1. **Homogeneous Faction Bonus**:
   Let $F = \{c.\text{faction} \mid c \in A\}$. The faction bonus activates **if and only if** $|F| = 1$ (every living active card shares the exact same alignment) **and**:
   - for the **player**, the sole alignment matches the player's profile faction (`required_faction = state["player_faction"]`);
   - for the **enemy**, any homogeneous alignment qualifies (`required_faction = None`).
   When active:
   - `DX` $\Rightarrow$ `faction_atk = +5%`, `faction_def = 0%`
   - `SX` $\Rightarrow$ `faction_atk = 0%`, `faction_def = +5%`
2. **Board Charisma**:
   $$\text{team\_charisma\_pct} = \sum_{c \in A} c.\text{charisma\_pct}$$
   Applies symmetrically to both ATK and DEF of all active cards on that side.
3. **Aura & Personal Passives**:
   - `aura_atk`: sum of `value` for every living ally on board with `PROPAGANDA_RADIOFONICA` (+10% ATK).
   - `aura_def`: sum of `value` for every living ally on board with `FASCIO_LITTORIO` (+10% DEF).
   - `personal_atk`: for a living card with `ORDINE_227`, adds `+value` (+15% ATK) when `hp <= max_hp * 0.5`.
4. **Effective Stats**:
   $$\text{atk\_pct} = \text{team\_charisma\_pct} + \text{faction\_atk} + \text{aura\_atk} + \text{personal\_atk}$$
   $$\text{def\_pct} = \text{team\_charisma\_pct} + \text{faction\_def} + \text{aura\_def}$$
   $$\text{effective\_attack} = \max\left(1,\; \operatorname{round}\left(\text{base\_attack} \cdot \left(1 + \frac{\text{atk\_pct}}{100}\right)\right)\right)$$
   $$\text{effective\_defense} = \max\left(1,\; \operatorname{round}\left(\text{base\_defense} \cdot \left(1 + \frac{\text{def\_pct}}{100}\right)\right)\right)$$
   Cards in reserve always display their unmodified `base_attack` and `base_defense`.
5. **Damage Calculation (`calculate_damage`)**:
   $$\text{damage} = \max\left(1,\; \operatorname{round}\left(\text{attacker.effective\_attack} - 0.5 \cdot \text{defender.effective\_defense}\right)\right)$$

### 5.2 Complete Passive Skill Matrix

| Card | Level | Code | Effect Type | Value | Trigger & Exact Rule |
| --- | :---: | --- | --- | :---: | --- |
| Adolf Hitler (`hitler`) | 3 | `PROPAGANDA_RADIOFONICA` | `AURA_ATK_PCT` | `+10%` | Continuous aura while alive on active board; buffs all allied active cards' ATK. |
| Benito Mussolini (`mussolini`) | 3 | `FASCIO_LITTORIO` | `AURA_DEF_PCT` | `+10%` | Continuous aura while alive on active board; buffs all allied active cards' DEF. |
| Iosif Stalin (`stalin`) | 3 | `ORDINE_227` | `LOW_HP_ATK_PCT` | `+15%` | Personal ATK bonus while alive and `hp <= max_hp * 0.5`. |
| Mao Zedong (`mao_zedong`) | 3 | `GUERRA_DI_POPOLO` | `TURN_END_HEAL_FLAT` | `+5 HP` | End of allied turn: heals the living active ally with lowest `(hp, slot)`, capped at `max_hp`. Logs `PASSIVE_HEAL`. |
| Gabibbo Supremo (`gabibbo`) | 4 (Boss) | `SPLASH_SUPREMO` | `BOSS_END_TURN_DRAIN` | `8 HP` | End of allied turn: deals 8 direct damage to the living opposing active card with highest `(hp, -slot)` (can KO it) and heals self up to 8 HP (capped at `max_hp`). Logs `PASSIVE_DRAIN`. |

---

## 6. Duel Finite State Machine (`fsm.py`)

The service implements the canonical Monster Tamers FSM (`docs_blob/game_core_state_machine/game_fsm.txt`) with four persisted states: `Setup` (transient during `POST /duels`), `PlayerTurn`, `WaitReplacement`, and `GameOver`.

### 6.1 Structural `match ... case` Action Dispatch
`apply_duel_action(state, action_payload)` matches on `(fsm_state, action_payload)`:

| Current State | Action Payload | Validation & Effect | Next State |
| --- | --- | --- | --- |
| `GameOver` | *any* | Raises `409 DUEL_ALREADY_FINISHED`. | `GameOver` |
| `PlayerTurn` or `WaitReplacement` | `{"action": "ESCAPE"}` | **100% guaranteed** escape (`escape_probability = 1.0`, no RNG roll); logs `ESCAPE`, sets `outcome = "escaped"`, `reward_card = None`. | `GameOver` |
| `PlayerTurn` | `{"action": "ATTACK", "attacker_instance_id": uuid, "target_slot": 0..2}` | Verifies living attacker in `player_active` (`422 INVALID_ATTACKER`) and living target in `enemy_active[slot]` (`422 INVALID_TARGET`). Applies damage $\rightarrow$ recalculates stats $\rightarrow$ player end-of-turn passives $\rightarrow$ if enemy total alive == 0, `GameOver (win)` $\rightarrow$ otherwise `_auto_promote_enemy_reserves` $\rightarrow$ `_execute_ai_turn` $\rightarrow$ `_finish_round_after_ai`. | `GameOver`, `WaitReplacement`, or `PlayerTurn` (`turn += 1`) |
| `PlayerTurn` | `{"action": "SWAP_CARD", "out_instance_id": uuid, "in_instance_id": uuid}` | Verifies living `out` card in `player_active` and living `in` card in `player_reserve` (`422 INVALID_SWAP`). Swaps slots $\rightarrow$ logs `SWAP_CARD` $\rightarrow$ recalculates stats $\rightarrow$ player end-of-turn passives $\rightarrow$ `_execute_ai_turn` $\rightarrow$ `_finish_round_after_ai`. | `GameOver`, `WaitReplacement`, or `PlayerTurn` (`turn += 1`) |
| `WaitReplacement` | `{"action": "CHOOSE_CARD", "in_instance_id": uuid}` | Finds first KO slot in `player_active` and living `in_instance_id` in `player_reserve` (`422 INVALID_REPLACEMENT`). Swaps them $\rightarrow$ logs `CHOOSE_CARD` $\rightarrow$ recalculates stats $\rightarrow$ recomputes `pending_replacements = min(ko_active, alive_reserve)`. If `pending > 0`, remains in `WaitReplacement`; otherwise increments `turn += 1` and returns to `PlayerTurn`. | `WaitReplacement` or `PlayerTurn` (`turn += 1`) |
| `WaitReplacement` | *other* | Raises `422 REPLACEMENT_REQUIRED`. | `WaitReplacement` |
| *any other* | *malformed* | Raises `422 INVALID_ACTION`. | Unchanged |

### 6.2 Enemy Auto-Promotion & Deterministic AI Turn
1. **Enemy Auto-Promotion (`_auto_promote_enemy_reserves`)**: Whenever an enemy active card is KO'd and a living enemy reserve exists, the first living reserve card is swapped into the KO slot, logged as `AUTO_REPLACE`, and board stats are recalculated before the AI attacks.
2. **AI Target Selection (`_execute_ai_turn`)**:
   - Attacker: living card in `enemy_active` maximizing `(effective_attack, -slot)` (highest effective attack; ties broken by lowest slot index).
   - Target: living card in `player_active` minimizing `(hp, slot)` (lowest remaining HP to secure KOs; ties broken by lowest slot index).
   - After applying damage and recalculating stats, enemy end-of-turn passives (`GUERRA_DI_POPOLO`, `SPLASH_SUPREMO`) run — note that `SPLASH_SUPREMO` can KO a player card even if the basic attack did not.
3. **Round Resolution (`_finish_round_after_ai`)**: Evaluates `(enemy_alive_total, player_alive_total)` via `match`:
   - `(0, _)` $\rightarrow$ `GameOver`, `outcome = "win"`
   - `(_, 0)` $\rightarrow$ `GameOver`, `outcome = "loss"`
   - Otherwise computes `pending_replacements = min(ko_player_active, alive_player_reserve)`: if `> 0`, enters `WaitReplacement` (`available_actions = ["CHOOSE_CARD", "ESCAPE"]`); else increments `turn += 1` and enters `PlayerTurn` (`available_actions` includes `"SWAP_CARD"` only when both `player_active` and `player_reserve` have at least one living card).

---

## 7. `DuelStateSnapshot` Contract (`schemas.py`)

Every state-producing duel endpoint (`POST /duels`, `GET /duels/active`, `GET /duels/{duel_id}`, `POST /duels/{duel_id}/action`) returns a complete, self-contained `DuelStateSnapshot` so the frontend never needs to reconstruct battle state from deltas:

| Field | Type | Description |
| --- | --- | --- |
| `duel_id` | `str` (UUID) | Unique duel identifier. |
| `encounter_id` | `str` | Campaign identifier (`stage_1`..`stage_8`). |
| `stage_number` | `int` (`1..8`) | Numeric stage index. |
| `is_boss` | `bool` | `true` only for `stage_8` (Gabibbo Supremo). |
| `fsm_state` | `"Setup" \| "PlayerTurn" \| "WaitReplacement" \| "GameOver"` | Current authoritative FSM state. |
| `turn` | `int` ($\ge 1$) | Current round counter. |
| `pending_replacements` | `int` ($\ge 0$) | Number of mandatory `CHOOSE_CARD` replacements remaining. |
| `available_actions` | `list[ActionType]` | Actions permitted right now (`[]` on `GameOver`). |
| `player_faction_bonus_active` | `bool` | Whether the player's homogeneous board bonus (+5% ATK/DEF) is active. |
| `enemy_faction_bonus_active` | `bool` | Whether the enemy's homogeneous board bonus is active. |
| `player_active`, `player_reserve` | `list[CardBattleState]` | 3 active + 2 reserve player cards with `slot`, `hp`, `max_hp`, `alive`, `base_*`, `effective_*`, `charisma_pct`, `image_url`, `passive_skill`. |
| `enemy_active`, `enemy_reserve` | `list[CardBattleState]` | 3 active + 2 reserve enemy cards (synthetic `instance_id`: `enemy-{active\|reserve}-{slot}-{card_id}`). |
| `combat_log` | `list[dict]` | Ordered list of battle events (`ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, `AUTO_REPLACE`, `PASSIVE_HEAL`, `PASSIVE_DRAIN`, `ESCAPE`). |
| `outcome` | `"win" \| "loss" \| "escaped" \| null` | Populated upon reaching `GameOver`. |
| `reward_card` | `dict \| null` | Minted card instance returned by `cards_team` on `"win"`, else `null`. |
| `unlocked_stage` | `int \| null` | Next stage number unlocked on first completion of `highest_unlocked_stage`, else `null`. |
| `updated_at` | `datetime` (UTC ISO-8601) | Timestamp of last FSM transition. |

---

## 8. Crash-Safe Dual Persistence (`US-25`) & SQLite Read/Write Pool (`repository.py`)

To satisfy `US-25` (zero progress loss across container crashes or Redis flushes) while maintaining low latency under load, `DuelsRepository` combines **Redis AOF** as a fast active-state store with **encrypted SQLite WAL** as the durable source of truth.

### 8.1 SQLite Schema & WAL Concurrency Model
`DuelsRepository.initialize()` configures SQLite with:
- `PRAGMA journal_mode = WAL;` — allows concurrent readers alongside writes without blocking.
- `PRAGMA synchronous = NORMAL;` — safe WAL durability without full per-commit fsync overhead.
- `PRAGMA foreign_keys = ON;`, `PRAGMA busy_timeout = 5000;`, `PRAGMA temp_store = MEMORY;`, `PRAGMA cache_size = -16000;` (16 MiB writer cache).

**Write/Read Connection Split**:
- **Single Writer**: One dedicated read-write `aiosqlite.Connection` serialized by `self._write_lock` (`asyncio.Lock`) for all mutating statements (`save_active_duel`, `finalize_duel`).
- **Read Pool**: For file-backed databases (bypassed when `sqlite_path == ":memory:"` in tests), `initialize()` opens `read_pool_size = 4` dedicated `aiosqlite.Connection` instances with `PRAGMA query_only = ON;` and `cache_size = -8000` managed via an `asyncio.Queue`. Read-only methods (`ping_db`, `get_progress`, `get_active_duel_for_user`, `get_duel_by_id`, `list_history`, `get_history_record`) borrow a reader through `_read_conn()` without contending on `_write_lock`.

**Tables**:
1. `player_progress(user_id PK, nonce BLOB, ciphertext BLOB, updated_at TEXT)` — encrypted `{highest_unlocked_stage, completed_stages, updated_at}`.
2. `active_duels_checkpoint(user_id PK, duel_id UNIQUE, nonce BLOB, ciphertext BLOB, updated_at TEXT)` + `idx_active_duels_duel_id(duel_id)` — encrypted active duel snapshot (at most one active duel per user).
3. `duel_history(duel_id PK, user_id TEXT, nonce BLOB, ciphertext BLOB, finished_at TEXT)` + `idx_duel_history_user_id(user_id, finished_at DESC)` — encrypted completed duels queried with bounded `ORDER BY finished_at DESC, rowid DESC LIMIT ?`.

### 8.2 Dual-Write, Atomic `MSET`, Crash Recovery & Atomic Finalization
- **Every FSM Transition (`save_active_duel`)**:
  1. Encrypts the duel state once using the user's derived key and AAD `duels:active_duel:{user_id}:{duel_id}`.
  2. Durably upserts `(user_id, duel_id, nonce, ciphertext, updated_at)` into SQLite `active_duels_checkpoint` under `_write_lock` and commits **first**.
  3. Writes the encrypted base64 JSON envelope (`user_id`, `nonce_b64`, `ciphertext_b64`) to `duels-redis` (`appendonly yes`, `appendfsync everysec`) in a **single atomic `MSET`** setting both `duel:{duel_id}` and `active_duel:{user_id}`. If Redis is temporarily unreachable, a warning is logged and the request still succeeds because the SQLite checkpoint is intact.
- **Crash Recovery & Redis Self-Healing (`get_active_duel_for_user`, `get_duel_by_id`)**:
  1. Attempts a fast lookup in `duels-redis`.
  2. On cache miss, decode mismatch, or Redis error, falls back to SQLite `active_duels_checkpoint`, decrypts and verifies integrity via AES-GCM, and proactively **re-populates Redis** (`_write_redis_active`) to heal the cache.
  3. For `get_duel_by_id`, if the ID is absent from both Redis and `active_duels_checkpoint`, it checks `duel_history` so finished duels remain inspectable via `GET /duels/{duel_id}`.
- **Atomic Finalization (`finalize_duel`)**:
  Within a single SQLite transaction under `_write_lock` (with `rollback()` on any exception):
  1. Reads current `player_progress` on the same write connection, updates `completed_stages` and `highest_unlocked_stage` on `"win"`, and re-encrypts it.
  2. Inserts the encrypted `history_record` into `duel_history`.
  3. Upserts the encrypted `player_progress`.
  4. Deletes the user's row from `active_duels_checkpoint`.
  5. Commits, then issues best-effort `DEL active_duel:{user_id} duel:{duel_id}` on Redis.

---

## 9. Security, Cryptography & Concurrency (`security.py`, `service.py`)

- **Zero-Trust Identity**: `require_authenticated_user` validates the `Authorization: Bearer <token>` header as an `RS256` JWT requiring `sub`, `exp`, `iat`, and `token_type == "access"`. The RSA public key PEM is cached on `app.state.jwt_public_key_pem` and parsed once via `@lru_cache(maxsize=16)` (`_load_public_key_object`) to eliminate per-request PEM deserialization overhead. `user_id` is taken exclusively from `claims["sub"]` and checked against `owner_id` on every duel/history lookup (`403 NOT_DUEL_OWNER`).
- **Internal Service Authentication**: `GET /internal/logs` requires `X-Internal-Service-Token`, verified in constant time with `hmac.compare_digest`.
- **Per-User Key Derivation & HKDF Cache**:
  `derive_user_key(master_key, user_id)` derives a 256-bit AES key via `HKDF-SHA256(salt=user_id.encode("utf-8"), info=b"duels_v1", length=32)`. Results are memoized in `@lru_cache(maxsize=4096)` (`_derive_user_key_cached`) so active gameplay avoids redundant KDF computations per turn.
- **Authenticated Encryption with Context-Bound AAD**:
  Every JSON payload stored in SQLite or Redis is serialized canonically (`separators=(",", ":")`, `sort_keys=True`) and encrypted with `AES-256-GCM` using a fresh 12-byte `os.urandom` nonce and table/user/record-scoped AAD:
  ```text
  duels:{table}:{user_id}:{record_id}
  ```
  where `table` is `"active_duel"`, `"player_progress"`, or `"duel_history"`. Any tampering, bit-flip, or cross-user/cross-table ciphertext swap raises `InvalidTag`, mapped to `500 DATA_INTEGRITY_ERROR`.
- **Per-User Concurrency Serialization**:
  `DuelsService._get_user_lock(user_id)` serializes `start_duel` and `perform_action` per player with an `asyncio.Lock`. This prevents race conditions such as starting two simultaneous duels, double-submitting the same turn, or double-granting rewards on `GameOver` while allowing different players to execute concurrently without global contention.

---

## 10. Inter-Service Integration (`cards_team` & `logger`)

### 10.1 `CardsTeamClient` (`cards_client.py` $\rightarrow$ `https://cards_team:8003`)
`CardsTeamClient` lazily creates a shared `httpx.AsyncClient` configured with:
- Custom TLS trust rooted at `CA_CERT_PATH` (`ssl.create_default_context(cafile=...)`),
- Connection pooling (`max_connections=500`, `max_keepalive_connections=100`) and `http_timeout_seconds` (default `5.0s`),
- Automatic `X-Internal-Service-Token` header on every request.

| Call Site | Downstream Request | Structural Response Handling (`match`) |
| --- | --- | --- |
| `start_duel` | `GET /internal/players/{user_id}/battle-context` | Expects `200` with `{"faction": "DX" \| "SX", "team": [5 cards]}`. Forwards `422` error payloads (e.g., incomplete team), maps network failures to `503 CARDS_TEAM_UNAVAILABLE` and malformed/unexpected responses to `502`. `DuelsService` then verifies that `active_instance_ids` (3) $\cup$ `reserve_instance_ids` (2) is an exact disjoint partition of those 5 `instance_id`s (`422 INVALID_DEPLOYMENT`). |
| `perform_action` (on `GameOver`) | `POST /internal/players/{user_id}/rewards` with `{"duel_id", "outcome", "reward_card_id"}` | Expects `200` with `{"duel_id", "outcome", "reward_card": ...}`. Executed **before** `finalize_duel` so a transient `cards_team` outage leaves the active duel intact for retry rather than losing the player's earned reward. |

### 10.2 Audit Logging (`log_buffer.py` $\leftarrow$ `logger:8005`)
`DuelsService` records structured events into the in-memory `AuditLogBuffer` (`deque(maxlen=log_buffer_max_events)`, default `1000`, guarded by `threading.Lock`):
- `DUEL_STARTED` (on `POST /duels`),
- `DUEL_TURN_ACTION` (on non-terminal `POST /duels/{id}/action`),
- `DUEL_ESCAPED` (on `ESCAPE`),
- `DUEL_FINISHED` (on `win` or `loss`),
- `STAGE_UNLOCKED` (when `unlocked_stage` is newly earned).

`logger:8005` polls `GET /internal/logs?since_id=<cursor>&limit=200` every 5 seconds and advances its cursor using `next_cursor`, maintaining zero outbound coupling from `duels` to `logger`.

---

## 11. Runtime Configuration (`config.py` & `compose.yaml`)

| Environment Variable | Required | Default | Description |
| --- | :---: | --- | --- |
| `PORT` | No | `8004` | Uvicorn HTTPS listening port. |
| `REDIS_URL` | No | `redis://duels-redis:6379/0` | Dedicated Redis AOF connection URL. |
| `SQLITE_PATH` | No | `/app/db/duels.db` | Persistent SQLite WAL database path (volume `duels_db`). |
| `CARDS_TEAM_URL` | No | `https://cards_team:8003` | Internal HTTPS base URL for `cards_team` (must start with `https://`). |
| `CATALOG_PATH` | No | `/app/cards/catalog.json` | Read-only mount of the canonical 20+1 card catalog. |
| `CA_CERT_PATH` | Yes | — | Root CA certificate verifying `cards_team` TLS. |
| `JWT_PUBLIC_KEY_PATH` | Yes | — | `RS256` public key PEM issued by `login`. |
| `DB_MASTER_KEY` | Yes | — | Master secret ($\ge 16$ raw bytes or $\ge 32$ decoded base64 bytes) feeding per-user HKDF-SHA256. |
| `INTERNAL_SERVICE_TOKEN` | Yes | — | Shared secret for `/internal/*` endpoints. |
| `HTTP_TIMEOUT_SECONDS` | No | `5.0` | Timeout for `cards_team` HTTPS requests. |
| `LOG_BUFFER_MAX_EVENTS` | No | `1000` | Ring-buffer capacity (`1..10000`) for `AuditLogBuffer`. |
| `TLS_CERT_PATH` / `TLS_KEY_PATH` | Container | `/app/secrets/duels.{crt,key}` | Service TLS certificate and private key for Uvicorn. |

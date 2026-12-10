# TODO — Duels Service (`src/backend/duels`)

**Owner**: Enrico Fiasco  
**Internal HTTPS Port**: `8004`  
**Dedicated Datastores**: `Redis` AOF (`duels-redis:6379`) + `SQLite` encrypted at-rest (`db/duels.db`)  
**References**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/duels.yaml](../../../docs/openapi/duels.yaml) · [docs_blob/game_core_state_machine/game_fsm.txt](../../../docs_blob/game_core_state_machine/game_fsm.txt)

---

## 1. Infrastructure & Dependencies Setup
- [x] Create `requirements.txt` with pinned versions from [requirements-common.txt](../../../requirements-common.txt) (`fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `httpx==0.29.0`, `PyJWT[crypto]==2.15.1`, `cryptography==51.0.0`, `aiosqlite==0.22.1`, `redis==8.2.0`).
- [x] Write `Dockerfile` (`python:3.12.8-slim`, `USER appuser` UID `10001`) with Uvicorn HTTPS on port `8004`.
- [x] Create `app/config.py`: `REDIS_URL`, `SQLITE_PATH`, `CARDS_TEAM_URL` (`https://cards_team:8003`), `CATALOG_PATH`, `CA_CERT_PATH`, `JWT_PUBLIC_KEY_PATH`, `DB_MASTER_KEY`, `INTERNAL_SERVICE_TOKEN`.
- [x] In `compose.yaml`, ensure `duels-redis` starts Redis with disk **AOF** persistence (`redis-server --appendonly yes --appendfsync always ...`).

## 2. Linear Campaign & Combat Rules (`app/campaigns.py`, `app/combat.py`)
- [x] Define the **8 linear stages** (`stage_1`..`stage_7` + `stage_8` **FINAL BOSS: Gabibbo Supremo** `gabibbo` with 2x/3x Lv.3 stats + the 4 Lv.3 cards `hitler`, `mussolini`, `stalin`, `mao_zedong`) with their drop rates (`easy`, `medium`, `hard`, `boss`) and `escape_probability = 1.0`.
- [x] Implement progression check:
  - New players start with `highest_unlocked_stage = 1`.
  - Starting a stage with `stage_number > highest_unlocked_stage` $\rightarrow$ `403 Forbidden` (`ENCOUNTER_LOCKED`).
  - All stages `<= highest_unlocked_stage` are freely **repeatable** (`US-12`).
- [x] Implement effective stats calculation:
  - **Board Faction Bonus**: check currently **living** cards on the board (1..3); apply `+5% ATK` (if `DX` and all `DX` matching the player's faction) or `+5% DEF` (if `SX` and all `SX`), otherwise `+0%` on a mixed board!
  - **Charisma**: sum of `charisma_pct` across all living cards on that side's board.
  - **Lv.3 Passives** (handled via `match passive_code`): `PROPAGANDA_RADIOFONICA` (+10% ATK aura), `FASCIO_LITTORIO` (+10% DEF aura), `ORDINE_227` (+15% ATK if `hp <= 0.5 * max_hp`), `GUERRA_DI_POPOLO` (+5 HP at end of turn to the living allied card on the board with the lowest HP).
  - **Damage**: `max(1, round(attacker_atk_eff - defender_def_eff * 0.5))`.

## 3. FSM State Machine & UI JSON Snapshot (`app/fsm.py`, `app/service.py`)
- [x] Implement transitions from [game_fsm.txt](../../../docs_blob/game_core_state_machine/game_fsm.txt) using **`match ... case`** on `(fsm_state, action_payload)`:
  - `ATTACK`: player attack $\rightarrow$ victory check (`enemy_total_alive == 0` $\rightarrow$ `AssignReward` $\rightarrow$ `UnlockNextStage` $\rightarrow$ `GameOver`), automatic AI reserve promotion if an enemy slot is KO'd, AI turn (attack on the living player card with the lowest HP), defeat check (`player_total_alive == 0` $\rightarrow$ `GameOver`), or transition to `WaitReplacement` if a player slot is KO'd and living reserves exist.
  - `SWAP_CARD`: swap 1 living card on the board with 1 living card on the bench, then AI turn.
  - `CHOOSE_CARD` (valid only in `WaitReplacement`): promote a living card from the bench to the empty slot; if no other empty slot remains, proceed to AI turn / `PlayerTurn`.
  - `ESCAPE` (valid in `PlayerTurn` and `WaitReplacement`): **100% guaranteed escape** (no random roll), immediately transitions to `FinalizeEscape -> GameOver` with `outcome = "escaped"`, no reward and no stage unlock.
- [x] Always build the full `DuelStateSnapshot` JSON payload (`fsm_state`, `turn`, `pending_replacements`, `available_actions`, `player_faction_bonus_active`, `enemy_faction_bonus_active`, `player_active`, `player_reserve`, `enemy_active`, `enemy_reserve`, `combat_log`, `outcome`, `reward_card`, `unlocked_stage`) ready for frontend visual rendering.

## 4. Crash-Safe Persistence (`app/repository.py`)
- [x] Derive per-user AES-256-GCM key via `HKDF-SHA256(DB_MASTER_KEY, salt=user_id)`.
- [x] **On every single FSM transition**: atomically save the encrypted snapshot both to **`duels-redis`** (`duel:{duel_id}`, `active_duel:{user_id}`) and to the **`active_duels_checkpoint`** table in `duels.db` (SQLite).
- [x] On `GET /duels/active`: read from Redis; if missing (e.g., after Redis crash/restart), check `active_duels_checkpoint` in SQLite, repopulate Redis, and return the exact snapshot!
- [x] At `GameOver`:
  - If `win`: draw `reward_card_id` from the stage drop rates and update `highest_unlocked_stage` in `duels.db` if `stage_number == highest_unlocked_stage`.
  - Call `POST https://cards_team:8003/internal/players/{user_id}/rewards` (`X-Internal-Service-Token`).
  - Save encrypted history record in `duels.db` (`duel_history`), delete active key from Redis and SQLite checkpoint.

## 5. Log Buffer & REST Endpoints (`app/log_buffer.py`, `app/routes.py`)
- [x] Event buffer (`DUEL_STARTED`, `DUEL_TURN_ACTION`, `DUEL_ESCAPED`, `DUEL_FINISHED`, `STAGE_UNLOCKED`) on `GET /internal/logs`.
- [x] Implement all endpoints in [docs/openapi/duels.yaml](../../../docs/openapi/duels.yaml):
  - `GET /health`, `GET /encounters`, `POST /duels`, `GET /duels/active`, `GET /duels/history`, `GET /duels/history/{duel_id}`, `GET /duels/{duel_id}`, `POST /duels/{duel_id}/action`, `GET /internal/logs`.

## 6. Verification & Testing
- [x] Unit tests in `src/backend/duels/tests/unit/`: full FSM (including `WaitReplacement` + `ESCAPE`), faction bonus only with homogeneous board, 4 Lv.3 passives, progressive unlock up to `stage_8` Boss + stage repeatability, recovery from SQLite checkpoint after simulated Redis flush.
- [x] Bruno component tests in `src/backend/duels/tests/component/` (`2xx` and `4xx` for every endpoint with `cards_team` stub).
- [x] Run `./scripts/run_tests.sh service duels` and `./scripts/run_tests.sh security duels`.

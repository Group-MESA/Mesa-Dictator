# Duels Service (`src/backend/duels`)

**Owner**: Enrico Fiasco  
**Internal HTTPS Port**: `8004`  
**Dedicated Datastores**: `Redis` AOF (`duels-redis:6379`) + `SQLite` (`db/duels.db`) encrypted at-rest per user (`HKDF-SHA256` + `AES-256-GCM`).

---

## Responsibilities & User Stories
- **8-Stage Linear Campaign + Final Boss (`US-17`)**: `stage_1`..`stage_7` + `stage_8` (**Gabibbo Supremo** + 4× Lv.3), with `escape_probability: 1.0`, progressive unlocking (`highest_unlocked_stage`), and free repeatability of unlocked stages (`US-12`).
- **Combat & Official FSM (`US-18`, `US-19`, `US-21`, `US-22`)**:
  - Actions handled via `match ... case`: `ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, `ESCAPE` (**100% guaranteed** escape).
  - **Board Faction Bonus**: `+5% ATK` (`DX`) or `+5% DEF` (`SX`) only when all living cards on the board share the same orientation.
  - **Charisma + Lv.3 & Boss Passives**: `PROPAGANDA_RADIOFONICA`, `FASCIO_LITTORIO`, `ORDINE_227`, `GUERRA_DI_POPOLO`, `SPLASH_SUPREMO`.
  - Complete `DuelStateSnapshot` JSON payload on every turn.
- **Crash-Safe Persistence (`US-25`)**: every FSM transition saves the per-user encrypted state both to `duels-redis` and to the `active_duels_checkpoint` table in `duels.db`, with automatic recovery on `GET /duels/active` even after a Redis restart or flush.
- **History & Audit (`US-20`, `US-23`, `US-24`)**: `GET /duels/{duel_id}`, `GET /duels/history`, `GET /duels/history/{duel_id}`, plus `GET /internal/logs` for `logger`.

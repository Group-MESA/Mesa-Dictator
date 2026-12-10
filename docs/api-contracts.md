# Monster Tamers — Architecture, Microservice Responsibilities & REST Contracts

Shared technical specification document for **Gruppo MESA** (Mario Stabile, Enrico Fiasco, Simone Infantino, Antonio Tamborrino). All pinned stack versions and style/security rules are defined in [GUIDELINE.md](../GUIDELINE.md).

---

## 1. Architecture Map & Data Flow

```text
+--------------------+         HTTPS (:8443)         +--------------------+
|     Frontend       | ----------------------------> |    API Gateway     |
| (SvelteKit 5,      |                               |    (Antonio)       |
|  container outside |                               |  Stateless + JWT   |
|  Compose network)  |                               |  + Rate Limiting   |
+--------------------+                               +--------------------+
                                                        |   |      |     |
          +---------------------------------------------+   |      |     +-------------------+
          |                                                 |      |                         |
          v                                                 v      v                         v
+--------------------+     HTTPS (verify + BF)     +--------------------+         +--------------------+
|   Registration     | <-------------------------- |       Login        |         |       Duels        |
|     (Simone)       |                             |      (Simone)      |         |      (Enrico)      |
| SQLite (enc) +     |                             | Redis (sessions +  |         | Redis (active FSM) |
| Redis (BF/rate)    |                             |  jti blacklist +   |         | SQLite (enc/hist)  |
+--------------------+                             |  BF cache, RS256)  |         +--------------------+
          ^                                        +--------------------+                    |
          |                                                  ^                               | HTTPS (team/reward)
          |                                                  |                               v
          |                                                  |                    +--------------------+
          |                                                  |                    |    Cards & Team    |
          |                                                  |                    |      (Enrico)      |
          |                                                  |                    | SQLite (enc) +     |
          |                                                  |                    | avatars + catalog  |
          |                                                  |                    +--------------------+
          |                                                  |                               ^
          |   Periodic pull (every 5s) GET /internal/logs    |                               |
          +------------------------+-------------------------+-------------------------------+
                                   |
                                   +-------- (also pulls from Gateway) ------+
                                   |                                         |
                         +--------------------+                              |
                         |       Logger       | -----------------------------+
                         |      (Mario)       |
                         |      MongoDB       |
                         +--------------------+
```

### Anti-Smell Verification
- **No Shared Database**: `registration` (SQLite + Redis), `login` (Redis), `cards_team` (SQLite), `duels` (Redis + SQLite), and `logger` (MongoDB) each own isolated datastores.
- **No Cyclic Dependencies (Acyclic DAG)**:
  - `gateway -> {registration, login, cards_team, duels}` (the Gateway exposes no proxy toward `logger` to keep the DAG cycle-free).
  - `login -> registration`
  - `duels -> cards_team`
  - `logger -> {gateway, registration, login, cards_team, duels}` (periodic **pull** only via `GET /internal/logs`).
- **Endpoint-based Interaction**: the only architectural smell permitted by official requirements.
- **Shared Infrastructure, Secrets & Docker Compose**: **Mario Stabile** (`scripts/generate_secrets.*`, `secrets/`, `compose.yaml`).

---

## 2. User Stories → Microservices → Endpoints Mapping

| ID | Priority | Status | Microservices | Main Endpoints (Gateway) | Notes & Key Criteria |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **US-01** | RED | Required | `gateway`, `registration` | `POST /api/v1/auth/register` | Creates account, Argon2id+pepper, DB DEK/KEK envelope encryption, Bloom Filter. |
| **US-02** | RED | Required | `gateway`, `login`, `registration` | `POST /api/v1/auth/token` | OAuth2 Password Grant (`username`, `password`), BF check, `RS256` JWT. |
| **US-03** | RED | Required | `gateway`, `cards_team`, `duels` | `GET /api/v1/player/profile`, `GET /api/v1/duels/active` | Restores collection, faction, team, stage progression, and saved match. |
| **US-04** | GREEN | Bonus (Implemented) | `gateway`, `cards_team` | `PUT /api/v1/player/avatar`, `GET /api/v1/player/avatar` | PNG/JPEG avatar upload max 2 MiB with magic-byte validation. |
| **US-05** | YELLOW | Required | `gateway`, `login`, all | All protected + `POST /api/v1/auth/logout` | Expired/invalid/revoked token on Redis -> `401 Unauthorized`. |
| **US-06** | YELLOW | Required | `gateway`, `cards_team` | `POST /api/v1/player/initialize` | Grants 5 random Level 1 cards to a new player (idempotent). |
| **US-07** | GREEN | Not Supported | - | - | Marked Not Supported in the team backlog. |
| **US-08** | GREEN | Bonus (Implemented) | `gateway`, `cards_team` | `POST /api/v1/player/initialize` | Faction choice `DX` (+5% ATK) or `SX` (+5% DEF) on a homogeneous board. |
| **US-09** | RED | Required | `gateway`, `cards_team` | `GET /api/v1/collection` | Returns only cards owned by the authenticated player (`sub`). |
| **US-10** | RED | Required | `gateway`, `cards_team` | `GET /api/v1/cards` | Returns all 20 cards from the official catalog. |
| **US-11** | RED | Required | `gateway`, `cards_team` | `GET /api/v1/cards/{card_id}`, `GET /api/v1/cards/{card_id}/image` | Full details (stats, faction, passive) and JPEG image. |
| **US-12** | RED | Required | `duels`, `cards_team` | `POST /api/v1/duels/{duel_id}/action` | Upon victory, `duels` grants a reward by calling `cards_team` internally (stages are repeatable). |
| **US-13** | GREEN | Not Supported | - | - | Marked Not Supported in the team backlog. |
| **US-14** | RED | Required | `gateway`, `cards_team` | `PUT /api/v1/team` | Creates/saves a team with 5 distinct owned cards. |
| **US-15** | RED | Required | `gateway`, `cards_team` | `PUT /api/v1/team` / `PATCH /api/v1/team/swap` | Replaces one card in the team with another owned card. |
| **US-16** | RED | Required | `gateway`, `cards_team` | `POST /api/v1/team/validate`, `PUT /api/v1/team` | Verifies exactly 5 owned cards with an explicit reason if invalid. |
| **US-17** | RED | Required | `gateway`, `duels` | `GET /api/v1/encounters` | Linear campaign (`stage_1`..`stage_8` Boss): difficulty, enemy team, reward rates, `escape_probability: 1.0`, unlock status. |
| **US-18** | RED | Required | `gateway`, `duels`, `cards_team` | `POST /api/v1/duels` | Starts an unlocked encounter deploying 3 active + 2 reserve cards from a valid team. |
| **US-19** | RED | Required | `duels` | `POST /api/v1/duels/{duel_id}/action` | Immediate victory when all 5 enemy cards reach 0 HP; unlocks the next stage if applicable. |
| **US-20** | RED | Required | `gateway`, `duels` | `GET /api/v1/duels/{duel_id}` | Shows final outcome, team used, and earned reward. |
| **US-21** | GREEN | Bonus (Implemented) | `gateway`, `duels` | `POST /api/v1/duels/{duel_id}/action` (`ESCAPE`) | 100% guaranteed escape with no probability roll; ends with `outcome = "escaped"`. |
| **US-22** | GREEN | Bonus (Implemented) | `gateway`, `duels` | `POST /api/v1/duels/{duel_id}/action` (`ATTACK`/`SWAP_CARD`/`ESCAPE`) | Applies turn action via `match` and hands turn over to the enemy AI. |
| **US-23** | RED | Required | `gateway`, `duels` | `GET /api/v1/duels/history` | Lists completed encounters (stage, date, outcome). |
| **US-24** | RED | Required | `gateway`, `duels` | `GET /api/v1/duels/history/{duel_id}` | Full details (turns, team used, damage, reward, outcome). |
| **US-25** | YELLOW | Required | `duels` (Redis + SQLite), `cards_team` | `GET /api/v1/duels/active` | Duel state persisted encrypted on Redis on every turn; resumable after disconnect. |
| **US-26** | GREEN | Not Supported | - | - | Marked Not Supported in the team backlog. |
| **US-27** | GREEN | Not Supported | - | - | Marked Not Supported in the team backlog. |
| **US-28** | RED | Required | `frontend` + `gateway` | Standalone SvelteKit container (`localhost:4173`) | Minimal UI connected exclusively to the HTTPS Gateway on `localhost:8443`. |

---

## 3. Official Game Rules (for `cards_team` and `duels`)

### 3.1 Catalog, Faction & Team
- Official catalog in [cards/catalog.json](../cards/catalog.json): **20 collectible cards** (10 Lv.1, 6 Lv.2, 4 Lv.3; 10 `DX`, 10 `SX`) + **1 unobtainable Final Boss card** (`gabibbo`, `level: 4`, `is_boss: true`, `obtainable: false`, stats ~2.5× compared to Lv.3 cards).
- **Player Initialization (`US-06`, `US-08`)**: player chooses a faction (`DX` or `SX`) and receives **5 random Level 1 cards** (each with a unique UUID `instance_id` in their collection).
- **Team Validation (`US-14..16`)**: exactly **5 distinct `instance_id`s** owned by the user (`sub`).

### 3.2 Stats, Board Faction Bonus & Combat
1. **Board Faction Bonus (Synergy Rule)**:
   - Evaluates the **living cards currently deployed on the board** (1..3 active cards).
   - The bonus applies **only if all living cards on the board share the same alignment (`DX` or `SX`)** and match the player's chosen faction (or on the AI side: all living enemy cards on the board share the same alignment):
     - All `DX` (and player `DX`): `+5%` to `attack` for all allied cards on the board.
     - All `SX` (and player `SX`): `+5%` to `defense` for all allied cards on the board.
     - Mixed board (`DX` and `SX` present simultaneously): `+0%` faction bonus.
2. **Team Charisma Bonus**:
   - Sum of `charisma_pct` of all living cards currently on the board (max 3 active cards per side).
   - `ATK_eff = attack * (1 + (team_charisma_pct + faction_atk_bonus + passive_atk_bonus) / 100)`
   - `DEF_eff = defense * (1 + (team_charisma_pct + faction_def_bonus + passive_def_bonus) / 100)`
3. **Unique Level 3 Passives**:
   - `Adolf Hitler` (`PROPAGANDA_RADIOFONICA`): `+10%` ATK to all allied cards on the board while alive on the board.
   - `Benito Mussolini` (`FASCIO_LITTORIO`): `+10%` DEF to all allied cards on the board while alive on the board.
   - `Iosif Stalin` (`ORDINE_227`): `+15%` personal ATK when `hp <= 0.5 * max_hp`.
   - `Mao Zedong` (`GUERRA_DI_POPOLO`): at the end of the allied turn, heals `+5 HP` (up to `max_hp`) on the allied card on the board with the lowest HP.
4. **Damage**:
   ```python
   damage = max(1, round(attacker_atk_eff - defender_def_eff * 0.5))
   ```

### 3.3 Duel Finite State Machine (`game_fsm.txt`)
Official states:
`Setup` $\rightarrow$ `PlayerTurn` $\rightarrow$ (`ResolveCombat` / `CheckWin` / `CheckReplacements` / `WaitReplacement` / `SwitchTurn`) $\rightarrow$ (`FinalizeEscape` | `AssignReward` $\rightarrow$ `UnlockNextStage`) $\rightarrow$ `GameOver`

Available actions in `PlayerTurn` (handled strictly via `match ... case`):
- `ATTACK`: attacks with a living card on the board toward a living enemy slot.
- `SWAP_CARD`: swaps a living card on the board with a living card in reserve (consumes the turn; then the AI attacks).
- `ESCAPE` (**US-21**): **100% guaranteed** escape (no probability check, no dice roll). Immediately ends the duel with `outcome = "escaped"` and increments the escape counter without granting a reward or unlocking a stage.

In `WaitReplacement` (when at least one active player card drops to `0 HP` with living reserves available):
- `CHOOSE_CARD`: promotes a living card from the reserve to the empty slot.
- `ESCAPE`: 100% guaranteed escape.

### 3.4 Linear Campaign & Final Boss (`US-17`, `US-12`)
Preset linear sequence of **8 encounters** with increasing difficulty. Defeating stage $k$ for the first time unlocks stage $k+1$ (`highest_unlocked_stage` persisted in `duels.db`). **All unlocked stages are repeatable** to earn new reward cards (`US-12`).

| Stage ID | # | Name | Difficulty | Enemy Team (5 cards) | Boss | Reward Drop Rate (on `win` only) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `stage_1` | 1 | Border Patrol | `easy` | 5× Lv.1 (`ceausescu`, `mengistu`, `salazar`, `duvalier`, `milosevic`) | No | 90% Lv.1, 10% Lv.2, 0% Lv.3 |
| `stage_2` | 2 | Coastal Garrison | `easy` | 5× Lv.1 (`pinochet`, `marcos`, `mobutu`, `gheddafi`, `tito`) | No | 80% Lv.1, 20% Lv.2, 0% Lv.3 |
| `stage_3` | 3 | Inner Outpost | `easy` | 4× Lv.1 + 1× Lv.2 (`idi_amin`) | No | 70% Lv.1, 30% Lv.2, 0% Lv.3 |
| `stage_4` | 4 | Frontline | `medium` | 3× Lv.1 + 2× Lv.2 (`franco`, `pol_pot`) | No | 50% Lv.1, 45% Lv.2, 5% Lv.3 |
| `stage_5` | 5 | Regional Command | `medium` | 2× Lv.1 + 3× Lv.2 (`castro`, `kim_il_sung`, `saddam_hussein`) | No | 35% Lv.1, 55% Lv.2, 10% Lv.3 |
| `stage_6` | 6 | General Staff | `hard` | 1× Lv.1 + 3× Lv.2 + 1× Lv.3 (`mussolini`) | No | 20% Lv.1, 55% Lv.2, 25% Lv.3 |
| `stage_7` | 7 | Elite Guard | `hard` | 3× Lv.2 + 2× Lv.3 (`stalin`, `hitler`) | No | 10% Lv.1, 50% Lv.2, 40% Lv.3 |
| `stage_8` | 8 | **FINAL BOSS: The Supreme Gabibbo** | `boss` | **Gabibbo (`gabibbo`, stats ~2.5× Lv.3)** + **4× Lv.3** (`hitler`, `mussolini`, `stalin`, `mao_zedong`) | **Yes** | 0% Lv.1, 35% Lv.2, 65% Lv.3 |

### 3.5 Battle State JSON Packet (`DuelStateSnapshot`) & Disconnect / Server Crash Recovery (`US-25`)

#### Client Visual Updates via JSON Packets
The SvelteKit frontend **never computes** stats, damage, or combat rules: on every response from `POST /duels`, `POST /duels/{duel_id}/action`, and `GET /duels/active`, it receives a complete JSON packet (`DuelStateSnapshot`) with the updated state of all 10 cards on the board and in reserve, ready for arena rendering:

```json
{
  "duel_id": "9f1c2b3a-...",
  "encounter_id": "stage_3",
  "stage_number": 3,
  "is_boss": false,
  "fsm_state": "PlayerTurn",
  "turn": 2,
  "pending_replacements": 0,
  "available_actions": ["ATTACK", "SWAP_CARD", "ESCAPE"],
  "player_faction_bonus_active": true,
  "enemy_faction_bonus_active": false,
  "player_active": [
    {
      "slot": 0,
      "instance_id": "uuid-1",
      "card_id": "pinochet",
      "name": "Augusto Pinochet",
      "faction": "DX",
      "level": 1,
      "hp": 14,
      "max_hp": 20,
      "alive": true,
      "base_attack": 22,
      "base_defense": 18,
      "effective_attack": 24,
      "effective_defense": 19,
      "charisma_pct": 3,
      "image_url": "/api/v1/cards/pinochet/image",
      "passive_skill": null
    }
  ],
  "player_reserve": [ ...2 CardBattleState with slot 0..1... ],
  "enemy_active": [ ...3 CardBattleState... ],
  "enemy_reserve": [ ...2 CardBattleState... ],
  "combat_log": [
    { "turn": 1, "actor": "player", "action": "ATTACK", "source": "pinochet", "target": "ceausescu", "damage": 14, "target_hp_left": 8 }
  ],
  "outcome": null,
  "reward_card": null,
  "unlocked_stage": null,
  "updated_at": "2026-12-03T20:50:00Z"
}
```

#### Crash-Safe State Machine Persistence
To ensure the player can resume **from the exact last FSM state** in case of either **client disconnect** or **server/container crash/restart**:
1. **Atomic save on every FSM transition**: whenever the FSM changes state (`Setup -> PlayerTurn`, `PlayerTurn -> WaitReplacement`, `SwitchTurn -> PlayerTurn`, etc.), `duels` serializes the full `DuelStateSnapshot` encrypted with a per-user key (`AES-256-GCM`) and atomically persists it to:
   - **`duels-redis`** configured with **AOF disk persistence (`--appendonly yes --appendfsync always`)** on a persistent Docker volume (`duel:{duel_id}` + `active_duel:{user_id}`).
   - **SQLite checkpoint in `duels.db`** (`active_duels_checkpoint` table encrypted at rest per user): if `duels` restarts or Redis loses memory, `duels` automatically reconstructs/reads the latest checkpoint saved in SQLite and repopulates Redis.
2. **Exact UI recovery**: upon reconnecting, the frontend calls `GET /api/v1/duels/active`. Based on the returned `fsm_state` and `available_actions` fields (`PlayerTurn` vs `WaitReplacement`), the client reopens the exact matching screen (normal player turn or mandatory reserve card selection) with updated HP for all cards.

---

## 4. Microservice Responsibilities & REST Contracts

All public endpoints on the **Gateway** use the `/api/v1/...` prefix. Each internal service (`gateway`, `registration`, `login`, `cards_team`, `duels`) also exposes `GET /health` (public) and `GET /internal/logs?since_id=0&limit=200` (protected by `X-Internal-Service-Token`) for `logger` polling.

---

### 4.1 API Gateway (`src/backend/gateway` — Owner: **Antonio**)
- **Port**: `8443` (HTTPS exposed on `localhost:8443`).
- **Responsibilities**:
  1. Single entry point for Frontend, Bruno integration, and Locust.
  2. Local `RS256` JWT validation (`jwt_public.pem`) + revocation check on `login` (`GET /internal/sessions/{jti}`).
  3. Rate limiting on `/api/v1/auth/*` (`429 Too Many Requests`), security headers, CORS for Frontend (`localhost:4173`), `X-Request-ID` propagation.
  4. Local event buffer exposed on `GET /internal/logs` for `logger` pull.

#### Gateway Routing Table
| Gateway Public Endpoint | Auth | Target Service & Internal Path |
| :--- | :--- | :--- |
| `GET /health` | Public | Local Gateway (`200 OK`) |
| `POST /api/v1/auth/register` | Public | `registration` `POST /register` |
| `POST /api/v1/auth/token` | Public | `login` `POST /token` |
| `POST /api/v1/auth/logout` | Bearer JWT | `login` `POST /logout` |
| `GET /api/v1/auth/session` | Bearer JWT | `login` `GET /session` |
| `POST /api/v1/player/initialize` | Bearer JWT | `cards_team` `POST /player/initialize` |
| `GET /api/v1/player/profile` | Bearer JWT | `cards_team` `GET /player/profile` |
| `PUT /api/v1/player/avatar` | Bearer JWT | `cards_team` `PUT /player/avatar` |
| `GET /api/v1/player/avatar` | Bearer JWT | `cards_team` `GET /player/avatar` |
| `GET /api/v1/cards` | Public | `cards_team` `GET /cards` |
| `GET /api/v1/cards/{card_id}` | Public | `cards_team` `GET /cards/{card_id}` |
| `GET /api/v1/cards/{card_id}/image` | Public | `cards_team` `GET /cards/{card_id}/image` |
| `GET /api/v1/collection` | Bearer JWT | `cards_team` `GET /collection` |
| `GET /api/v1/team` | Bearer JWT | `cards_team` `GET /team` |
| `PUT /api/v1/team` | Bearer JWT | `cards_team` `PUT /team` |
| `PATCH /api/v1/team/swap` | Bearer JWT | `cards_team` `PATCH /team/swap` |
| `POST /api/v1/team/validate` | Bearer JWT | `cards_team` `POST /team/validate` |
| `GET /api/v1/encounters` | Bearer JWT | `duels` `GET /encounters` |
| `POST /api/v1/duels` | Bearer JWT | `duels` `POST /duels` |
| `GET /api/v1/duels/active` | Bearer JWT | `duels` `GET /duels/active` |
| `GET /api/v1/duels/history` | Bearer JWT | `duels` `GET /duels/history` |
| `GET /api/v1/duels/history/{duel_id}` | Bearer JWT | `duels` `GET /duels/history/{duel_id}` |
| `GET /api/v1/duels/{duel_id}` | Bearer JWT | `duels` `GET /duels/{duel_id}` |
| `POST /api/v1/duels/{duel_id}/action` | Bearer JWT | `duels` `POST /duels/{duel_id}/action` |

---

### 4.2 Registration Service (`src/backend/registration` — Owner: **Simone**)
- **Internal Port**: `8001` (HTTPS) | **Datastore**: `SQLite` (`db/registration.db`) + `Redis` (`registration-redis`).
- **Responsibilities & Cryptography**:
  1. Validates `username` (`^[a-zA-Z0-9_]{3,24}$`), `password` (>= 8 chars), optional `email`.
  2. Password hashed with **Argon2id + PEPPER**.
  3. **Per-user Envelope Encryption**: generates a random AES-256-GCM `user_dek` at registration, encrypts sensitive user fields (`email` and PII) with `user_dek`, and wraps `user_dek` using a KEK derived from the user's password (`PBKDF2-HMAC-SHA256` + unique `kdf_salt` stored in the user record).
  4. Maintains and serves the **Bloom Filter** (`GET /internal/bloom-filter`) of registered usernames.
  5. Verifies credentials on `POST /internal/verify-credentials` (unwrapping/verifying hash + DEK) and buffers events on `GET /internal/logs`.

#### `registration` Endpoints
- `GET /health` $\rightarrow$ `200 OK`
- `POST /register` (Public — **US-01**): Body `{"username", "password", "email"}` $\rightarrow$ `201 Created` `{"user_id", "username", "created_at"}` | `409 Conflict` (`USERNAME_ALREADY_EXISTS`) | `422`
- `GET /internal/bloom-filter` (`X-Internal-Service-Token`): `200 OK` `{"version", "bit_size", "hash_count", "salt", "bitset_b64"}`
- `POST /internal/verify-credentials` (`X-Internal-Service-Token`): Body `{"username", "password"}` $\rightarrow$ `200 OK` `{"valid": true, "user_id", "username"}` | `401 Unauthorized`
- `GET /internal/logs?since_id=0&limit=200` (`X-Internal-Service-Token`): `200 OK` `{"next_cursor": 15, "events": [...]}`

---

### 4.3 Login Service (`src/backend/login` — Owner: **Simone**)
- **Internal Port**: `8002` (HTTPS) | **Datastore**: `Redis` (`login-redis`).
- **Responsibilities**:
  1. Downloads and updates the **Bloom Filter** from `registration` (`GET /internal/bloom-filter`) into `login-redis`.
  2. `POST /token` OAuth2 Password Grant (`application/x-www-form-urlencoded`): checks local BF (with fast refresh if stale); if absent, returns `401` immediately; if present, calls `registration` `POST /internal/verify-credentials`.
  3. Issues `RS256` JWTs (`sub`, `username`, `jti`, `iat`, `exp`, `token_type="access"`), stores `session:{jti}` on Redis, handles revocation `POST /logout` (`revoked:{jti}` on Redis), and exposes JWKS and `GET /internal/logs`.

#### `login` Endpoints
- `GET /health` $\rightarrow$ `200 OK`
- `POST /token` (**US-02**): `200 OK` `{"access_token", "token_type": "bearer", "expires_in": 1800}` | `401` | `422`
- `POST /logout` (Bearer JWT — **US-05**): `200 OK` `{"message": "Session revoked successfully."}` | `401`
- `GET /session` (Bearer JWT): `200 OK` `{"user_id", "username", "jti", "expires_at"}` | `401`
- `GET /.well-known/jwks.json`: `200 OK`
- `GET /internal/sessions/{jti}` (`X-Internal-Service-Token`): `200 OK` `{"jti", "active", "revoked"}`
- `GET /internal/logs?since_id=0&limit=200` (`X-Internal-Service-Token`): `200 OK`

---

### 4.4 Cards & Team Service (`src/backend/cards_team` — Owner: **Enrico**)
- **Internal Port**: `8003` (HTTPS) | **Datastore**: `SQLite` encrypted at rest with per-user keys (`HKDF-SHA256` + `AES-256-GCM`) + avatars + `cards/catalog.json`.
- **Responsibilities**:
  1. 20-card catalog and JPEG images.
  2. Profile initialization (`DX`/`SX` + 5 Lv.1 starters), player profile, PNG/JPEG avatar max 2 MiB (magic-byte check).
  3. Collection, 5-`instance_id` owned team, team validation, internal endpoints for `duels`, and `GET /internal/logs`.

#### `cards_team` Endpoints
- `GET /health` $\rightarrow$ `200 OK`
- `GET /cards` (`?level=&faction=` — **US-10**) $\rightarrow$ `200 OK`
- `GET /cards/{card_id}` (**US-11**) $\rightarrow$ `200 OK` | `404`
- `GET /cards/{card_id}/image` (**US-11**) $\rightarrow$ `200 OK` (`image/jpeg`) | `404`
- `POST /player/initialize` (Bearer JWT — **US-06, US-08**): Body `{"faction": "DX"|"SX"}` $\rightarrow$ `201` | `409` | `422`
- `GET /player/profile` (Bearer JWT — **US-03**) $\rightarrow$ `200 OK`
- `PUT /player/avatar` (Bearer JWT — **US-04**) $\rightarrow$ `200` | `400` | `413`
- `GET /player/avatar` (Bearer JWT — **US-04**) $\rightarrow$ `200` | `404`
- `GET /collection` (Bearer JWT — **US-09**) $\rightarrow$ `200`
- `GET /team` (Bearer JWT — **US-14**) $\rightarrow$ `200`
- `PUT /team` (Bearer JWT — **US-14..16**) $\rightarrow$ `200` | `403` | `422`
- `PATCH /team/swap` (Bearer JWT — **US-15**) $\rightarrow$ `200` | `403` | `422`
- `POST /team/validate` (Bearer JWT — **US-16**) $\rightarrow$ `200` `{"valid": bool, "reason": str|null}`
- `GET /internal/players/{user_id}/battle-context` (`X-Internal-Service-Token`) $\rightarrow$ `200` | `422`
- `POST /internal/players/{user_id}/rewards` (`X-Internal-Service-Token`) $\rightarrow$ `200`
- `GET /internal/logs?since_id=0&limit=200` (`X-Internal-Service-Token`) $\rightarrow$ `200`

---

### 4.5 Duels Service (`src/backend/duels` — Owner: **Enrico**)
- **Internal Port**: `8004` (HTTPS) | **Datastore**: `Redis` (`duels-redis`) + `SQLite` (`db/duels.db`), both with per-user payloads encrypted at rest (`AES-256-GCM` + `HKDF-SHA256` per `user_id`).
- **Responsibilities**:
  1. Linear campaign `stage_1`..`stage_8` (Boss), unlock check (`stage_number <= highest_unlocked_stage`), repeatability of unlocked stages.
  2. Combat FSM handled via `match ... case` on actions (`ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, `ESCAPE`).
  3. Damage calculation with Charisma, Lv.3 passives, and **board Faction Bonus** (only when all living cards on the board share the same `DX` or `SX` alignment).
  4. Active persistence on Redis (**US-25**), completed match history on SQLite (**US-23/24**), reward/stats notification to `cards_team`, event buffer on `GET /internal/logs`.

#### `duels` Endpoints
- `GET /health` $\rightarrow$ `200 OK`
- `GET /encounters` (Bearer JWT — **US-17**) $\rightarrow$ `200 OK` `{"highest_unlocked_stage": 1, "encounters": [...]}`
- `POST /duels` (Bearer JWT — **US-18**): Body `{"encounter_id": "stage_1", "active_instance_ids": [...3], "reserve_instance_ids": [...2]}` $\rightarrow$ `201 Created` | `403` (`ENCOUNTER_LOCKED`) | `404` | `409` (`ACTIVE_DUEL_EXISTS`) | `422`
- `GET /duels/active` (Bearer JWT — **US-25**) $\rightarrow$ `200` | `404`
- `GET /duels/{duel_id}` (Bearer JWT — **US-20**) $\rightarrow$ `200` | `403` | `404`
- `POST /duels/{duel_id}/action` (Bearer JWT — **US-19, US-21, US-22**): Body `ATTACK` | `SWAP_CARD` | `CHOOSE_CARD` | `ESCAPE` $\rightarrow$ `200` | `403` | `404` | `409` | `422`
- `GET /duels/history` (Bearer JWT — **US-23**) $\rightarrow$ `200 OK`
- `GET /duels/history/{duel_id}` (Bearer JWT — **US-24**) $\rightarrow$ `200 OK` | `403` | `404`
- `GET /internal/logs?since_id=0&limit=200` (`X-Internal-Service-Token`) $\rightarrow$ `200`

---

### 4.6 Logger Service (`src/backend/logger` — Owner: **Mario**)
- **Internal Port**: `8005` (HTTPS) | **Datastore**: `MongoDB` (`logger-mongo`, database `mesa_logs`, collection `events`).
- **Responsibilities (Pull Architecture)**:
  1. Runs an async background scheduler/task every `5s` calling `GET /internal/logs?since_id=<cursor>&limit=200` (with `X-Internal-Service-Token`) on `gateway`, `registration`, `login`, `cards_team`, and `duels`.
  2. Normalizes payloads with `match ... case`, strips/masks sensitive keys (`password`, `token`, `authorization`, `dek`, `kek`, `secret`), and persists to MongoDB with indexes on `(service, event_id)`, `user_id`, `timestamp`, and `event_type`.
  3. Tracks the per-service cursor in MongoDB (`poll_cursors`) so `logger` restarts neither lose nor duplicate logs.
  4. Exposes `GET /logs` for audit/debug queries filtered by `sub` (Bearer JWT) or internal audit (`X-Internal-Service-Token`).

#### `logger` Endpoints
- `GET /health` $\rightarrow$ `200 OK` (includes last poll status per service)
- `GET /logs` (Bearer JWT or `X-Internal-Service-Token`): Query `?service=&event_type=&limit=50` $\rightarrow$ `200 OK` `{"count": 10, "logs": [...]}` | `401` | `422`
- `POST /logs/poll-now` (`X-Internal-Service-Token` — optional/useful for Bruno component tests): triggers an immediate pull cycle from all services and returns the ingested event count $\rightarrow$ `200 OK` `{"polled_services": 5, "ingested": 12}` | `403`

---

## 5. Complete Testing Structure

- **Unit (`src/backend/<service>/tests/unit/`)**: `./scripts/run_tests.sh unit [service|all]` (`uv run python -m pytest`) — tests for FSM (`ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, `ESCAPE`), homogeneous vs. mixed board faction bonus, campaign stages `1..8` + Boss, `match ... case` pattern matching, envelope encryption & HKDF, Bloom Filter, and pull log buffer.
- **Bruno Component (`src/backend/<service>/tests/component/`)**: all 5 internal services with at least one `2xx` test and one `4xx` test per endpoint (including `GET /internal/logs` and `POST /logs/poll-now` on `logger` with isolated target stubs/mocks), runnable with `./scripts/run_tests.sh component [service|all]`.
- **Bruno Integration (`tests/integration/bruno/`)**: end-to-end flow against `https://localhost:8443` through stage 1 victory $\rightarrow$ stage 2 unlock, stage 1 replay, guaranteed `ESCAPE`, `US-25` recovery, and `US-05` logout/revocation (`./scripts/run_tests.sh integration`).
- **System & Locust (`tests/system/`)**: secrets infrastructure tests (`tests/system/test_generate_secrets.py`) and Locust load tests (`tests/system/locust/locustfile.py`) targeting `https://localhost:8443` exclusively.

# TODO — Duels Service (`src/backend/duels`)

**Owner**: Enrico Fiasco  
**Porta interna HTTPS**: `8004`  
**Datastore dedicati**: `Redis` AOF (`duels-redis:6379`) + `SQLite` cifrato at-rest (`db/duels.db`)  
**Riferimenti**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/duels.yaml](../../../docs/openapi/duels.yaml) · [docs_blob/game_core_state_machine/game_fsm.txt](../../../docs_blob/game_core_state_machine/game_fsm.txt)

---

## 1. Setup Infrastruttura & Dipendenze
- [x] Creare `requirements.txt` con versioni bloccate di [requirements-common.txt](../../../requirements-common.txt) (`fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `httpx==0.29.0`, `PyJWT[crypto]==2.15.1`, `cryptography==51.0.0`, `aiosqlite==0.22.1`, `redis==8.2.0`).
- [x] Scrivere `Dockerfile` (`python:3.12.8-slim`, `USER appuser` UID `10001`) con Uvicorn HTTPS sulla porta `8004`.
- [x] Creare `app/config.py`: `REDIS_URL`, `SQLITE_PATH`, `CARDS_TEAM_URL` (`https://cards_team:8003`), `CATALOG_PATH`, `CA_CERT_PATH`, `JWT_PUBLIC_KEY_PATH`, `DB_MASTER_KEY`, `INTERNAL_SERVICE_TOKEN`.
- [x] Nel `compose.yaml` assicurarsi che `duels-redis` avvii Redis con persistenza su disco **AOF** (`redis-server --appendonly yes --appendfsync always ...`).

## 2. Campagna Lineare & Regole Combattimento (`app/campaigns.py`, `app/combat.py`)
- [x] Definire i **8 stage lineari** (`stage_1`..`stage_7` + `stage_8` **BOSS FINALE: Gabibbo Supremo** `gabibbo` con stats 2x/3x Lv.3 + le 4 carte Lv.3 `hitler`, `mussolini`, `stalin`, `mao_zedong`) con relativi drop rate (`easy`, `medium`, `hard`, `boss`) ed `escape_probability = 1.0`.
- [x] Implementare controllo progressione:
  - Nuovo player parte con `highest_unlocked_stage = 1`.
  - Avviare uno stage con `stage_number > highest_unlocked_stage` $\rightarrow$ `403 Forbidden` (`ENCOUNTER_LOCKED`).
  - Tutti gli stage `<= highest_unlocked_stage` sono **ripetibili** liberamente (`US-12`).
- [x] Implementare calcolo statistiche effettive:
  - **Faction Bonus di tavolo**: controllare le carte **vive** attualmente in campo (1..3); applicare `+5% ATK` (se `DX` e tutte `DX` concordi con fazione player) oppure `+5% DEF` (se `SX` e tutte `SX`), altrimenti `+0%` su tavolo misto!
  - **Carisma**: somma `charisma_pct` di tutte le carte vive sul tavolo del proprio lato.
  - **Passive Lv.3** (gestite via `match passive_code`): `PROPAGANDA_RADIOFONICA` (+10% ATK aura), `FASCIO_LITTORIO` (+10% DEF aura), `ORDINE_227` (+15% ATK se `hp <= 0.5 * max_hp`), `GUERRA_DI_POPOLO` (+5 HP a fine turno alla carta alleata viva in campo con meno HP).
  - **Danno**: `max(1, round(attacker_atk_eff - defender_def_eff * 0.5))`.

## 3. Macchina a Stati FSM & Snapshot JSON per UI (`app/fsm.py`, `app/service.py`)
- [x] Implementare le transizioni di [game_fsm.txt](../../../docs_blob/game_core_state_machine/game_fsm.txt) usando **`match ... case`** su `(fsm_state, action_payload)`:
  - `ATTACK`: attacco player $\rightarrow$ verifica vittoria (`enemy_total_alive == 0` $\rightarrow$ `AssignReward` $\rightarrow$ `UnlockNextStage` $\rightarrow$ `GameOver`), promozione automatica riserva AI se uno slot nemico va KO, turno AI (attacco su carta viva player con meno HP), verifica sconfitta (`player_total_alive == 0` $\rightarrow$ `GameOver`), oppure ingresso in `WaitReplacement` se uno slot player è KO e ci sono riserve vive.
  - `SWAP_CARD`: scambia 1 carta viva in campo con 1 viva in panchina, poi turno AI.
  - `CHOOSE_CARD` (valido solo in `WaitReplacement`): promuove la carta viva dalla panchina allo slot vuoto; se nessun altro slot vuoto passa a turno AI / `PlayerTurn`.
  - `ESCAPE` (valido in `PlayerTurn` e `WaitReplacement`): **fuga assicurata al 100%** (nessun tiro random), termina subito in `FinalizeEscape -> GameOver` con `outcome = "escaped"`, senza reward né sblocco stage.
- [x] Costruire sempre il pacchetto JSON completo `DuelStateSnapshot` (`fsm_state`, `turn`, `pending_replacements`, `available_actions`, `player_faction_bonus_active`, `enemy_faction_bonus_active`, `player_active`, `player_reserve`, `enemy_active`, `enemy_reserve`, `combat_log`, `outcome`, `reward_card`, `unlocked_stage`) pronto per il rendering visivo del frontend.

## 4. Persistenza Crash-Safe (`app/repository.py`)
- [x] Derivare chiave AES-256-GCM per utente tramite `HKDF-SHA256(DB_MASTER_KEY, salt=user_id)`.
- [x] **Ad ogni singola transizione FSM**: salvare lo snapshot cifrato atomicamente sia su **`duels-redis`** (`duel:{duel_id}`, `active_duel:{user_id}`) sia nella tabella **`active_duels_checkpoint`** su `duels.db` (SQLite).
- [x] Su `GET /duels/active`: leggere da Redis; se assente (es. dopo crash/restart Redis), controllare `active_duels_checkpoint` su SQLite, ripopolare Redis e restituire lo snapshot esatto!
- [x] A `GameOver`:
  - Se `win`: sorteggiare `reward_card_id` dai drop rate dello stage e aggiornare `highest_unlocked_stage` in `duels.db` se `stage_number == highest_unlocked_stage`.
  - Chiamare `POST https://cards_team:8003/internal/players/{user_id}/rewards` (`X-Internal-Service-Token`).
  - Salvare record storico cifrato in `duels.db` (`duel_history`), eliminare chiave attiva da Redis e checkpoint SQLite.

## 5. Log Buffer & Endpoint REST (`app/log_buffer.py`, `app/routes.py`)
- [x] Buffer eventi (`DUEL_STARTED`, `DUEL_TURN_ACTION`, `DUEL_ESCAPED`, `DUEL_FINISHED`, `STAGE_UNLOCKED`) su `GET /internal/logs`.
- [x] Implementare tutti gli endpoint in [docs/openapi/duels.yaml](../../../docs/openapi/duels.yaml):
  - `GET /health`, `GET /encounters`, `POST /duels`, `GET /duels/active`, `GET /duels/history`, `GET /duels/history/{duel_id}`, `GET /duels/{duel_id}`, `POST /duels/{duel_id}/action`, `GET /internal/logs`.

## 6. Verifica & Testing
- [x] Unit test in `src/backend/duels/tests/unit/`: FSM completa (incluso `WaitReplacement` + `ESCAPE`), faction bonus solo con tavolo omogeneo, 4 passive Lv.3, sblocco progressivo fino a `stage_8` Boss + ripetibilità stage, recovery da checkpoint SQLite dopo simulato svuotamento Redis.
- [x] Bruno component tests in `src/backend/duels/tests/component/` (`2xx` e `4xx` per ogni endpoint con stub di `cards_team`).
- [x] Eseguire `./scripts/run_tests.sh service duels` e `./scripts/run_tests.sh security duels`.

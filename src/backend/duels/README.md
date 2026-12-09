# Duels Service (`src/backend/duels`)

**Owner**: Enrico Fiasco  
**Porta interna HTTPS**: `8004`  
**Datastore dedicati**: `Redis` AOF (`duels-redis:6379`) + `SQLite` (`db/duels.db`) cifrati at-rest per utente (`HKDF-SHA256` + `AES-256-GCM`).

---

## Responsabilità & User Stories
- **Campagna lineare 8 stage + Boss Finale (`US-17`)**: `stage_1`..`stage_7` + `stage_8` (**Gabibbo Supremo** + 4× Lv.3), con `escape_probability: 1.0`, sblocco progressivo (`highest_unlocked_stage`) e ripetibilità libera degli stage sbloccati (`US-12`).
- **Combattimento & FSM ufficiale (`US-18`, `US-19`, `US-21`, `US-22`)**:
  - Azioni gestite via `match ... case`: `ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, `ESCAPE` (fuga assicurata al **100%**).
  - **Faction Bonus di tavolo**: `+5% ATK` (`DX`) o `+5% DEF` (`SX`) solo quando tutte le carte vive in campo condividono lo stesso orientamento.
  - **Carisma + Passive Lv.3 & Boss**: `PROPAGANDA_RADIOFONICA`, `FASCIO_LITTORIO`, `ORDINE_227`, `GUERRA_DI_POPOLO`, `SPLASH_SUPREMO`.
  - Pacchetto completo `DuelStateSnapshot` JSON ad ogni turno.
- **Persistenza Crash-Safe (`US-25`)**: ogni transizione FSM salva lo stato cifrato per utente sia su `duels-redis` sia sul checkpoint `active_duels_checkpoint` in `duels.db`, con ripristino automatico su `GET /duels/active` anche in caso di riavvio o svuotamento di Redis.
- **Storico & Audit (`US-20`, `US-23`, `US-24`)**: `GET /duels/{duel_id}`, `GET /duels/history`, `GET /duels/history/{duel_id}`, più `GET /internal/logs` per `logger`.

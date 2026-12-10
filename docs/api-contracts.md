# Monster Tamers — Architettura, Compiti Microservizi & Contratti REST

Documento di specifica tecnica condivisa del **Gruppo MESA** (Mario Stabile, Enrico Fiasco, Simone Infantino, Antonio Tamborrino). Tutte le versioni bloccate dello stack e le regole di stile/sicurezza sono definite in [GUIDELINE.md](../GUIDELINE.md).

---

## 1. Mappa Architetturale & Flusso Dati

```text
+--------------------+         HTTPS (:8443)         +--------------------+
|     Frontend       | ----------------------------> |    API Gateway     |
| (SvelteKit 5,      |                               |    (Antonio)       |
|  container fuori   |                               |  Stateless + JWT   |
|  da Compose net)   |                               |  + Rate Limiting   |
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
          |   Pull periodico (ogni 5s) GET /internal/logs    |                               |
          +------------------------+-------------------------+-------------------------------+
                                   |
                                   +-------- (pull anche da Gateway) --------+
                                   |                                         |
                         +--------------------+                              |
                         |       Logger       | -----------------------------+
                         |      (Mario)       |
                         |      MongoDB       |
                         +--------------------+
```

### Verifica Anti-Smells
- **Nessun Shared Database**: `registration` (SQLite + Redis), `login` (Redis), `cards_team` (SQLite), `duels` (Redis + SQLite), `logger` (MongoDB) possiedono datastore isolati.
- **Nessuna Dipendenza Ciclica (DAG Aciclico)**:
  - `gateway -> {registration, login, cards_team, duels}` (il Gateway non espone proxy verso `logger` per mantenere il DAG privo di cicli).
  - `login -> registration`
  - `duels -> cards_team`
  - `logger -> {gateway, registration, login, cards_team, duels}` (solo **pull** periodico `GET /internal/logs`).
- **Endpoint-based Interaction**: unico smell tollerato dai requisiti ufficiali.
- **Infrastruttura condivisa, Segreti & Docker Compose**: **Mario Stabile** (`scripts/generate_secrets.*`, `secrets/`, `compose.yaml`).

---

## 2. Tracciamento User Stories → Microservizi → Endpoint

| ID | Priorità | Stato | Microservizi | Endpoint Principali (Gateway) | Note & Criteri Chiave |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **US-01** | RED | Obbligatoria | `gateway`, `registration` | `POST /api/v1/auth/register` | Crea account, Argon2id+pepper, envelope encryption DEK/KEK su DB, Bloom Filter. |
| **US-02** | RED | Obbligatoria | `gateway`, `login`, `registration` | `POST /api/v1/auth/token` | OAuth2 Password Grant (`username`, `password`), BF check, JWT `RS256`. |
| **US-03** | RED | Obbligatoria | `gateway`, `cards_team`, `duels` | `GET /api/v1/player/profile`, `GET /api/v1/duels/active` | Ripristino collezione, fazione, team, progressione stage e partita salvata. |
| **US-04** | GREEN | Bonus (Implementata) | `gateway`, `cards_team` | `PUT /api/v1/player/avatar`, `GET /api/v1/player/avatar` | Upload avatar PNG/JPEG max 2 MiB con controllo magic bytes. |
| **US-05** | YELLOW | Obbligatoria | `gateway`, `login`, tutti | Tutti i protetti + `POST /api/v1/auth/logout` | Token scaduto/invalido/revocato su Redis -> `401 Unauthorized`. |
| **US-06** | YELLOW | Obbligatoria | `gateway`, `cards_team` | `POST /api/v1/player/initialize` | Assegna 5 carte casuali di Livello 1 al nuovo player (idempotente). |
| **US-07** | GREEN | Not Supported | - | - | Dichiarata Not Supported nel backlog del gruppo. |
| **US-08** | GREEN | Bonus (Implementata) | `gateway`, `cards_team` | `POST /api/v1/player/initialize` | Scelta fazione `DX` (+5% ATK) o `SX` (+5% DEF) sul tavolo omogeneo. |
| **US-09** | RED | Obbligatoria | `gateway`, `cards_team` | `GET /api/v1/collection` | Restituisce solo le carte possedute dal player autenticato (`sub`). |
| **US-10** | RED | Obbligatoria | `gateway`, `cards_team` | `GET /api/v1/cards` | Restituisce tutte le 20 carte del catalogo ufficiale. |
| **US-11** | RED | Obbligatoria | `gateway`, `cards_team` | `GET /api/v1/cards/{card_id}`, `GET /api/v1/cards/{card_id}/image` | Dettagli completi (stats, fazione, passiva) e immagine JPEG. |
| **US-12** | RED | Obbligatoria | `duels`, `cards_team` | `POST /api/v1/duels/{duel_id}/action` | A fine vittoria, `duels` assegna reward chiamando `cards_team` internamente (stage ripetibili). |
| **US-13** | GREEN | Not Supported | - | - | Dichiarata Not Supported nel backlog del gruppo. |
| **US-14** | RED | Obbligatoria | `gateway`, `cards_team` | `PUT /api/v1/team` | Crea/salva il team con 5 carte possedute distinte. |
| **US-15** | RED | Obbligatoria | `gateway`, `cards_team` | `PUT /api/v1/team` / `PATCH /api/v1/team/swap` | Sostituisce una carta nel team con un'altra carta posseduta. |
| **US-16** | RED | Obbligatoria | `gateway`, `cards_team` | `POST /api/v1/team/validate`, `PUT /api/v1/team` | Verifica esattamente 5 carte possedute con motivo esplicito se invalido. |
| **US-17** | RED | Obbligatoria | `gateway`, `duels` | `GET /api/v1/encounters` | Campagna lineare (`stage_1`..`stage_8` Boss): difficoltà, team nemico, reward rates, `escape_probability: 1.0`, stato sblocco. |
| **US-18** | RED | Obbligatoria | `gateway`, `duels`, `cards_team` | `POST /api/v1/duels` | Avvia scontro sbloccato schierando 3 carte in campo + 2 in riserva dal team valido. |
| **US-19** | RED | Obbligatoria | `duels` | `POST /api/v1/duels/{duel_id}/action` | Vittoria immediata a 0 HP di tutte e 5 le carte avversarie; sblocca stage successivo se applicabile. |
| **US-20** | RED | Obbligatoria | `gateway`, `duels` | `GET /api/v1/duels/{duel_id}` | Mostra esito finale, team utilizzato e reward ottenuto. |
| **US-21** | GREEN | Bonus (Implementata) | `gateway`, `duels` | `POST /api/v1/duels/{duel_id}/action` (`ESCAPE`) | Fuga assicurata al 100% senza tiro probabilistico; chiude con `outcome = "escaped"`. |
| **US-22** | GREEN | Bonus (Implementata) | `gateway`, `duels` | `POST /api/v1/duels/{duel_id}/action` (`ATTACK`/`SWAP_CARD`/`ESCAPE`) | Applica azione del turno tramite `match` e passa all'AI avversaria. |
| **US-23** | RED | Obbligatoria | `gateway`, `duels` | `GET /api/v1/duels/history` | Lista encounter completati (stage, data, esito). |
| **US-24** | RED | Obbligatoria | `gateway`, `duels` | `GET /api/v1/duels/history/{duel_id}` | Dettaglio completo (turni, team usato, danni, reward, esito). |
| **US-25** | YELLOW | Obbligatoria | `duels` (Redis + SQLite), `cards_team` | `GET /api/v1/duels/active` | Stato duello persistito cifrato su Redis ad ogni turno; riprendibile dopo disconnessione. |
| **US-26** | GREEN | Not Supported | - | - | Dichiarata Not Supported nel backlog del gruppo. |
| **US-27** | GREEN | Not Supported | - | - | Dichiarata Not Supported nel backlog del gruppo. |
| **US-28** | RED | Obbligatoria | `frontend` + `gateway` | Container SvelteKit standalone (`localhost:4173`) | UI minimale collegata esclusivamente al Gateway HTTPS su `localhost:8443`. |

---

## 3. Regole di Gioco Ufficiali (per `cards_team` e `duels`)

### 3.1 Catalogo, Fazione & Team
- Catalogo ufficiale in [cards/catalog.json](../cards/catalog.json): **20 carte collezionabili** (10 Lv.1, 6 Lv.2, 4 Lv.3; 10 `DX`, 10 `SX`) + **1 carta Boss Finale non ottenibile** (`gabibbo`, `level: 4`, `is_boss: true`, `obtainable: false`, statistiche ~2.5× rispetto alle carte Lv.3).
- **Inizializzazione Player (`US-06`, `US-08`)**: sceglie la fazione (`DX` o `SX`) e riceve **5 carte casuali di Livello 1** (ciascuna con un `instance_id` UUID univoco nella collezione).
- **Validazione Team (`US-14..16`)**: esattamente **5 `instance_id` distinti** posseduti dall'utente (`sub`).

### 3.2 Statistiche, Faction Bonus sul Tavolo & Combattimento
1. **Bonus Fazione sul Tavolo (Regola Sinergia)**:
   - Si osservano le **carte vive attualmente schierate sul tavolo** (1..3 carte attive).
   - Il bonus si applica **solo se tutte le carte vive sul tavolo hanno lo stesso segno (`DX` o `SX`)** e coincidono con la fazione scelta dal player (oppure lato AI: tutte le carte vive avversarie sul tavolo condividono lo stesso segno):
     - Tutte `DX` (e player `DX`): `+5%` su `attack` di tutte le carte alleate sul tavolo.
     - Tutte `SX` (e player `SX`): `+5%` su `defense` di tutte le carte alleate sul tavolo.
     - Tavolo misto (`DX` e `SX` presenti contemporaneamente): `+0%` faction bonus.
2. **Bonus Carisma di Squadra**:
   - Somma di `charisma_pct` di tutte le carte attualmente vive in campo (max 3 carte attive per lato).
   - `ATK_eff = attack * (1 + (team_charisma_pct + faction_atk_bonus + passive_atk_bonus) / 100)`
   - `DEF_eff = defense * (1 + (team_charisma_pct + faction_def_bonus + passive_def_bonus) / 100)`
3. **Passive Uniche Livello 3**:
   - `Adolf Hitler` (`PROPAGANDA_RADIOFONICA`): `+10%` ATK a tutte le carte alleate in campo mentre è vivo in campo.
   - `Benito Mussolini` (`FASCIO_LITTORIO`): `+10%` DEF a tutte le carte alleate in campo mentre è vivo in campo.
   - `Iosif Stalin` (`ORDINE_227`): `+15%` ATK personale quando `hp <= 0.5 * max_hp`.
   - `Mao Zedong` (`GUERRA_DI_POPOLO`): a fine turno alleato, cura `+5 HP` (fino a `max_hp`) alla carta alleata in campo con meno HP.
4. **Danno**:
   ```python
   damage = max(1, round(attacker_atk_eff - defender_def_eff * 0.5))
   ```

### 3.3 Macchina a Stati del Duello (`game_fsm.txt`)
Stati ufficiali:
`Setup` $\rightarrow$ `PlayerTurn` $\rightarrow$ (`ResolveCombat` / `CheckWin` / `CheckReplacements` / `WaitReplacement` / `SwitchTurn`) $\rightarrow$ (`FinalizeEscape` | `AssignReward` $\rightarrow$ `UnlockNextStage`) $\rightarrow$ `GameOver`

Azioni disponibili in `PlayerTurn` (gestite rigorosamente via `match ... case`):
- `ATTACK`: attacca con una carta viva in campo verso uno slot nemico vivo.
- `SWAP_CARD`: scambia una carta viva in campo con una viva in panchina (consuma il turno; poi attacca l'AI).
- `ESCAPE` (**US-21**): fuga **assicurata al 100%** (nessun check probabilistico, nessun tiro di dado). Termina immediatamente il duello con `outcome = "escaped"`, incrementa il contatore fughe senza assegnare reward né sbloccare stage.

In `WaitReplacement` (quando almeno una carta in campo del player scende a `0 HP` con riserve vive disponibili):
- `CHOOSE_CARD`: promuove una carta viva dalla riserva allo slot vuoto.
- `ESCAPE`: fuga assicurata al 100%.

### 3.4 Campagna Lineare & Boss Finale (`US-17`, `US-12`)
Sequenza lineare preimpostata di **8 scontri** a difficoltà crescente. Sconfiggere lo stage $k$ per la prima volta sblocca lo stage $k+1$ (`highest_unlocked_stage` persistito in `duels.db`). **Tutti gli stage già sbloccati sono ripetibili** per ottenere nuove carte reward (`US-12`).

| Stage ID | # | Nome | Difficoltà | Team Avversario (5 carte) | Boss | Drop Rate Reward (solo su `win`) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `stage_1` | 1 | Pattuglia di Confine | `easy` | 5× Lv.1 (`ceausescu`, `mengistu`, `salazar`, `duvalier`, `milosevic`) | No | 90% Lv.1, 10% Lv.2, 0% Lv.3 |
| `stage_2` | 2 | Guarnigione Costiera | `easy` | 5× Lv.1 (`pinochet`, `marcos`, `mobutu`, `gheddafi`, `tito`) | No | 80% Lv.1, 20% Lv.2, 0% Lv.3 |
| `stage_3` | 3 | Avamposto Interno | `easy` | 4× Lv.1 + 1× Lv.2 (`idi_amin`) | No | 70% Lv.1, 30% Lv.2, 0% Lv.3 |
| `stage_4` | 4 | Linea del Fronte | `medium` | 3× Lv.1 + 2× Lv.2 (`franco`, `pol_pot`) | No | 50% Lv.1, 45% Lv.2, 5% Lv.3 |
| `stage_5` | 5 | Comando Regionale | `medium` | 2× Lv.1 + 3× Lv.2 (`castro`, `kim_il_sung`, `saddam_hussein`) | No | 35% Lv.1, 55% Lv.2, 10% Lv.3 |
| `stage_6` | 6 | Stato Maggiore | `hard` | 1× Lv.1 + 3× Lv.2 + 1× Lv.3 (`mussolini`) | No | 20% Lv.1, 55% Lv.2, 25% Lv.3 |
| `stage_7` | 7 | Guardia Scelta | `hard` | 3× Lv.2 + 2× Lv.3 (`stalin`, `hitler`) | No | 10% Lv.1, 50% Lv.2, 40% Lv.3 |
| `stage_8` | 8 | **BOSS FINALE: Il Gabibbo Supremo** | `boss` | **Gabibbo (`gabibbo`, stats ~2.5× Lv.3)** + **4× Lv.3** (`hitler`, `mussolini`, `stalin`, `mao_zedong`) | **Sì** | 0% Lv.1, 35% Lv.2, 65% Lv.3 |

### 3.5 Pacchetto JSON Stato Battaglia (`DuelStateSnapshot`) & Ripresa dopo Disconnessione / Crash Server (`US-25`)

#### Aggiornamento Visivo del Client tramite Pacchetti JSON
Il frontend SvelteKit **non calcola mai** statistiche, danni o regole di combattimento: riceve ad ogni risposta di `POST /duels`, `POST /duels/{duel_id}/action` e `GET /duels/active` un pacchetto JSON completo (`DuelStateSnapshot`) con lo stato aggiornato di tutte le 10 carte sul tavolo e in panchina, già pronto per il rendering dell'arena:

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
  "player_reserve": [ ...2 CardBattleState con slot 0..1... ],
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

#### Persistenza Crash-Safe della Macchina a Stati
Per garantire che il giocatore possa riprendere **esattamente dall'ultimo stato della FSM** sia in caso di **disconnessione client** sia in caso di **crash/riavvio del server o del container**:
1. **Salvataggio atomico ad ogni transizione FSM**: ogni volta che la FSM cambia stato (`Setup -> PlayerTurn`, `PlayerTurn -> WaitReplacement`, `SwitchTurn -> PlayerTurn`, ecc.), `duels` serializza l'intero `DuelStateSnapshot` cifrato con chiave per-utente (`AES-256-GCM`) e lo salva atomicamente su:
   - **`duels-redis`** configurato con persistenza su disco **AOF (`--appendonly yes --appendfsync always`)** su volume Docker persistente (`duel:{duel_id}` + `active_duel:{user_id}`).
   - **Checkpoint SQLite in `duels.db`** (tabella `active_duels_checkpoint` cifrata at-rest per utente): in caso di riavvio di `duels` o perdita di memoria di Redis, `duels` ricostruisce/legge automaticamente l'ultimo checkpoint salvato su SQLite e ripopola Redis!
2. **Ripresa esatta su UI**: al riconnettersi, il frontend chiama `GET /api/v1/duels/active`. In base al campo `fsm_state` e `available_actions` restituiti dal JSON (`PlayerTurn` vs `WaitReplacement`), il client riapre esattamente la schermata corretta (turno di gioco normale oppure selezione obbligatoria della carta di riserva) con gli HP aggiornati di tutte le carte.

---

## 4. Compiti e Contratti REST per Microservizio

Tutti gli endpoint pubblici sul **Gateway** usano prefisso `/api/v1/...`. Ogni servizio interno (`gateway`, `registration`, `login`, `cards_team`, `duels`) espone inoltre `GET /health` (pubblico) e `GET /internal/logs?since_id=0&limit=200` (protetto da `X-Internal-Service-Token`) per il polling di `logger`.

---

### 4.1 API Gateway (`src/backend/gateway` — Owner: **Antonio**)
- **Porta**: `8443` (HTTPS esposta su `localhost:8443`).
- **Compiti**:
  1. Unico entry point per Frontend, Bruno integration e Locust.
  2. Validazione JWT `RS256` locale (`jwt_public.pem`) + verifica revoca su `login` (`GET /internal/sessions/{jti}`).
  3. Rate limiting su `/api/v1/auth/*` (`429 Too Many Requests`), security headers, CORS per Frontend (`localhost:4173`), propagazione `X-Request-ID`.
  4. Buffer eventi locale esposto su `GET /internal/logs` per il pull di `logger`.

#### Tabella Routing del Gateway
| Endpoint Pubblico Gateway | Auth | Servizio Target & Path Interno |
| :--- | :--- | :--- |
| `GET /health` | Pubblico | Locale Gateway (`200 OK`) |
| `POST /api/v1/auth/register` | Pubblico | `registration` `POST /register` |
| `POST /api/v1/auth/token` | Pubblico | `login` `POST /token` |
| `POST /api/v1/auth/logout` | Bearer JWT | `login` `POST /logout` |
| `GET /api/v1/auth/session` | Bearer JWT | `login` `GET /session` |
| `POST /api/v1/player/initialize` | Bearer JWT | `cards_team` `POST /player/initialize` |
| `GET /api/v1/player/profile` | Bearer JWT | `cards_team` `GET /player/profile` |
| `PUT /api/v1/player/avatar` | Bearer JWT | `cards_team` `PUT /player/avatar` |
| `GET /api/v1/player/avatar` | Bearer JWT | `cards_team` `GET /player/avatar` |
| `GET /api/v1/cards` | Pubblico | `cards_team` `GET /cards` |
| `GET /api/v1/cards/{card_id}` | Pubblico | `cards_team` `GET /cards/{card_id}` |
| `GET /api/v1/cards/{card_id}/image` | Pubblico | `cards_team` `GET /cards/{card_id}/image` |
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
- **Porta interna**: `8001` (HTTPS) | **Datastore**: `SQLite` (`db/registration.db`) + `Redis` (`registration-redis`).
- **Compiti & Crittografia**:
  1. Validazione `username` (`^[a-zA-Z0-9_]{3,24}$`), `password` (>= 8 char), `email` opzionale.
  2. Password hashata con **Argon2id + PEPPER**.
  3. **Envelope Encryption per-utente**: genera una `user_dek` AES-256-GCM random alla registrazione, cifra i campi sensibili dell'utente (`email` e PII) con la `user_dek`, e cifra (*wrap*) la `user_dek` tramite KEK derivata dalla password dell'utente (`PBKDF2-HMAC-SHA256` + `kdf_salt` univoco salvato nel record utente).
  4. Mantiene e serve il **Bloom Filter** (`GET /internal/bloom-filter`) degli username registrati.
  5. Verifica credenziali su `POST /internal/verify-credentials` (sbloccando/verificando hash + DEK) e bufferizza eventi su `GET /internal/logs`.

#### Endpoint `registration`
- `GET /health` $\rightarrow$ `200 OK`
- `POST /register` (Pubblico — **US-01**): Body `{"username", "password", "email"}` $\rightarrow$ `201 Created` `{"user_id", "username", "created_at"}` | `409 Conflict` (`USERNAME_ALREADY_EXISTS`) | `422`
- `GET /internal/bloom-filter` (`X-Internal-Service-Token`): `200 OK` `{"version", "bit_size", "hash_count", "salt", "bitset_b64"}`
- `POST /internal/verify-credentials` (`X-Internal-Service-Token`): Body `{"username", "password"}` $\rightarrow$ `200 OK` `{"valid": true, "user_id", "username"}` | `401 Unauthorized`
- `GET /internal/logs?since_id=0&limit=200` (`X-Internal-Service-Token`): `200 OK` `{"next_cursor": 15, "events": [...]}`

---

### 4.3 Login Service (`src/backend/login` — Owner: **Simone**)
- **Porta interna**: `8002` (HTTPS) | **Datastore**: `Redis` (`login-redis`).
- **Compiti**:
  1. Scarica e aggiorna su `login-redis` il **Bloom Filter** da `registration` (`GET /internal/bloom-filter`).
  2. `POST /token` OAuth2 Password Grant (`application/x-www-form-urlencoded`): controlla BF locale (con refresh rapido se stale); se assente restituisce subito `401`; se presente chiama `registration` `POST /internal/verify-credentials`.
  3. Emette JWT `RS256` (`sub`, `username`, `jti`, `iat`, `exp`, `token_type="access"`), registra `session:{jti}` su Redis, gestisce revoca `POST /logout` (`revoked:{jti}` su Redis), espone JWKS e `GET /internal/logs`.

#### Endpoint `login`
- `GET /health` $\rightarrow$ `200 OK`
- `POST /token` (**US-02**): `200 OK` `{"access_token", "token_type": "bearer", "expires_in": 1800}` | `401` | `422`
- `POST /logout` (Bearer JWT — **US-05**): `200 OK` `{"message": "Session revoked successfully."}` | `401`
- `GET /session` (Bearer JWT): `200 OK` `{"user_id", "username", "jti", "expires_at"}` | `401`
- `GET /.well-known/jwks.json`: `200 OK`
- `GET /internal/sessions/{jti}` (`X-Internal-Service-Token`): `200 OK` `{"jti", "active", "revoked"}`
- `GET /internal/logs?since_id=0&limit=200` (`X-Internal-Service-Token`): `200 OK`

---

### 4.4 Cards & Team Service (`src/backend/cards_team` — Owner: **Enrico**)
- **Porta interna**: `8003` (HTTPS) | **Datastore**: `SQLite` cifrato at-rest con chiavi per-utente (`HKDF-SHA256` + `AES-256-GCM`) + avatar + `cards/catalog.json`.
- **Compiti**:
  1. Catalogo 20 carte e immagini JPEG.
  2. Inizializzazione profilo (`DX`/`SX` + 5 starter Lv.1), profilo player, avatar PNG/JPEG max 2 MiB (check magic bytes).
  3. Collezione, team da 5 `instance_id` posseduti, validazione team, endpoint interni per `duels` e `GET /internal/logs`.

#### Endpoint `cards_team`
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
- **Porta interna**: `8004` (HTTPS) | **Datastore**: `Redis` (`duels-redis`) + `SQLite` (`db/duels.db`), entrambi con payload per-utente cifrati a riposo (`AES-256-GCM` + `HKDF-SHA256` per `user_id`).
- **Compiti**:
  1. Campagna lineare `stage_1`..`stage_8` (Boss), verifica sblocco (`stage_number <= highest_unlocked_stage`), ripetibilità stage sbloccati.
  2. Macchina a stati FSM gestita via `match ... case` su azioni (`ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, `ESCAPE`).
  3. Calcolo danno con Carisma, passive Lv.3 e **Faction Bonus di tavolo** (solo se tutte le carte vive in campo hanno lo stesso segno `DX` o `SX`).
  4. Persistenza attiva su Redis (**US-25**), storico completati su SQLite (**US-23/24**), notifica reward/stats a `cards_team`, buffer eventi su `GET /internal/logs`.

#### Endpoint `duels`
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
- **Porta interna**: `8005` (HTTPS) | **Datastore**: `MongoDB` (`logger-mongo`, database `mesa_logs`, collection `events`).
- **Compiti (Pull Architecture)**:
  1. Esegue un background scheduler/task async ogni `5s` che chiama `GET /internal/logs?since_id=<cursor>&limit=200` (con `X-Internal-Service-Token`) su `gateway`, `registration`, `login`, `cards_team`, `duels`.
  2. Normalizza i payload con `match ... case`, rimuove/maschera eventuali chiavi sensibili (`password`, `token`, `authorization`, `dek`, `kek`, `secret`), e persiste su MongoDB con indici su `(service, event_id)`, `user_id`, `timestamp`, `event_type`.
  3. Mantiene il cursore per ciascun servizio in MongoDB (`poll_cursors`) così eventuali riavvii di `logger` non perdono né duplicano i log.
  4. Espone `GET /logs` per consultazione audit/debug filtrata per `sub` (Bearer JWT) o per audit interno (`X-Internal-Service-Token`).

#### Endpoint `logger`
- `GET /health` $\rightarrow$ `200 OK` (include stato ultimo polling per servizio)
- `GET /logs` (Bearer JWT oppure `X-Internal-Service-Token`): Query `?service=&event_type=&limit=50` $\rightarrow$ `200 OK` `{"count": 10, "logs": [...]}` | `401` | `422`
- `POST /logs/poll-now` (`X-Internal-Service-Token` — opzionale/utile per Bruno component test): forza un ciclo immediato di pull dai servizi e restituisce il conteggio eventi ingeriti $\rightarrow$ `200 OK` `{"polled_services": 5, "ingested": 12}` | `403`

---

## 5. Struttura Completa del Testing

- **Unit (`src/backend/<service>/tests/unit/`)**: `./scripts/run_tests.sh unit [service|all]` (`uv run python -m pytest`) — test su FSM (`ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, `ESCAPE`), faction bonus di tavolo omogeneo vs misto, campagna stage `1..8` + Boss, pattern matching `match ... case`, envelope encryption & HKDF, Bloom Filter, buffer log pull.
- **Bruno Component (`src/backend/<service>/tests/component/`)**: tutti e 5 i servizi interni con almeno 1 test `2xx` e 1 test `4xx` per ogni endpoint (inclusi `GET /internal/logs` e `POST /logs/poll-now` su `logger` con stub/mock dei target in isolamento), eseguibili con `./scripts/run_tests.sh component [service|all]`.
- **Bruno Integration (`tests/integration/bruno/`)**: flusso completo contro `https://localhost:8443` fino a vittoria stage 1 $\rightarrow$ sblocco stage 2, ripetizione stage 1, `ESCAPE` assicurata, ripresa `US-25`, logout/revoca `US-05` (`./scripts/run_tests.sh integration`).
- **System & Locust (`tests/system/`)**: test infrastruttura segreti (`tests/system/test_generate_secrets.py`) e test di carico Locust (`tests/system/locust/locustfile.py`) con target esclusivo `https://localhost:8443`.

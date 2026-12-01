# Specifica delle Rotte REST API — Progetto Mesa-Dictator (Monster Tamers)

Questo documento definisce tutte le rotte REST API suddivise sui **5 microservizi backend definitivi** del progetto (`api-gtw`, `auth`, `game-core`, `battle`, `log-service`, escluso `frontend`), basandosi su [functional_requirements_updated.pdf](file:///home/mario/Github/Mesa-Dictator/documents/functional_requirements_updated.pdf), [project-backlog.pdf](file:///home/mario/Github/Mesa-Dictator/documents/project-backlog.pdf), [acceptance-criteria.pdf](file:///home/mario/Github/Mesa-Dictator/documents/acceptance-criteria.pdf), [game_fsm.txt](file:///home/mario/Github/Mesa-Dictator/documents/game_core_state_machine/game_fsm.txt) e [macro-architettura.png](file:///home/mario/Github/Mesa-Dictator/documents/architetture/macro-architettura/macro-architettura.png).

> [!IMPORTANT]
> **Principi dell'Architettura Finale:**
> 1. **5 Microservizi Backend (FastAPI + Gunicorn `UvicornWorker` TLS):** `api-gtw` (stateless), `auth` (`register + login + session/profile`), `game-core` (`gamelogic/game_fsm + collection + teams`), `battle` (`encounter session/crash recovery + history`), `log-service` (`audit & event logging`).
> 2. **Database-per-Service (Nessun DB Manager, Nessun Redis):** ogni servizio stateful gestisce in esclusiva il proprio datastore cifrato at-rest con `Fernet`: SQLite `WAL` dedicato per `auth`, `game-core` e `battle`; PostgreSQL 16 TLS dedicato per `log-service`.
> 3. **OAuth2 + JWT `RS256` & Autorizzazione Decentralizzata:** `auth` è l'unico emittente (`jwt_private.pem`), mentre `api-gtw` e tutti i servizi interni verificano il Bearer JWT tramite `jwt_public.pem` (`Depends(require_auth)`).
> 4. **Fazioni (`Right` / `Left` - US-08 & US-06):** sono documentate entrambe le varianti di scelta starter pack da 5 carte (contestuale alla registrazione o al primo login); la scelta assegna **5 carte iniziali di solo `Level 1`** della fazione scelta e applica il **bonus di fazione** (`+5% Attacco` per `DX`/`Right`, `+5% Difesa` per `SX`/`Left`, sommato al `Carisma`).

---

## 1. Architettura a 5 Microservizi

```mermaid
flowchart LR
    FE["Frontend (Web UI)\nContainer Standalone"] -- "HTTPS REST :5005\n(OAuth2 JWT RS256)" --> GW["1. api-gtw\nFastAPI + Gunicorn TLS"]

    subgraph Docker Compose Network
        GW -- "/api/auth/*" --> AUTH["2. auth\n(register + login + profile)"]
        GW -- "/api/catalogue/*\n/api/collection/*\n/api/team*" --> GC["3. game-core\n(gamelogic/FSM + collection + teams)"]
        GW -- "/api/encounters/*\n/api/history/*" --> BAT["4. battle\n(encounter + history)"]
        GW -. "/api/logs" .-> LOG["5. log-service\n(centralized logging)"]

        AUTH -. "Internal HTTPS:\nInit starter pack" .-> GC
        BAT -- "Internal HTTPS:\nValidate team • FSM init/step • Reward" --> GC

        GW -. "BackgroundTasks\nPOST /internal/logs" .-> LOG
        AUTH -. "BackgroundTasks\nPOST /internal/logs" .-> LOG
        GC -. "BackgroundTasks\nPOST /internal/logs" .-> LOG
        BAT -. "BackgroundTasks\nPOST /internal/logs" .-> LOG

        AUTH === AUTHDB[("auth.db\nSQLite WAL")]
        GC === GCDB[("game_core.db\nSQLite WAL")]
        BAT === BATDB[("battle.db\nSQLite WAL")]
        LOG === PG[("postgres-logs\nPostgreSQL 16 TLS")]
    end
```

---

## 2. Rotte Esterne (Client $\rightarrow$ `1. api-gtw` $\rightarrow$ Microservizi)

Tutte le chiamate dal Frontend passano esclusivamente per **`api-gtw`** (`https://localhost:5005`), che espone le rotte sotto `/api/...`, applica rate limiting e payload cap (`413`), pre-verifica il token JWT `RS256` e inoltra la richiesta al microservizio competente in HTTPS. Tutte le validazioni usano Pydantic v2 *reject, do not repair* restituendo `400 {"error": "<code>", "message": "<text>"}`.

---

### Microservizio 2: `auth` (`register + login + session/profile` — `SQLite: auth.db`)
Gestisce creazione account (**US-01**), password hashing `hashlib.scrypt`, login OAuth2/JWT `RS256` (**US-02**), recupero stato sessione (**US-03**), revoca token su tabella SQLite `revoked_tokens` e scadenza sessione (**US-05**), nonché profilo/avatar giocatore (**US-04**).

| Metodo | Rotta `api-gtw` | Rotta Interna `auth` | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `POST` | `/api/auth/register` | `POST /register` | Pubblica | **US-01** | **Registrazione standard (senza scelta immediata del mazzo).**<br>• **Body:** `{ "username": "...", "password": "..." }`<br>• **Logica:** Verifica unicità username su `auth.db`, esegue `hashlib.scrypt` + salt 16 byte e salva l'utente con campi sensibili cifrati `Fernet`.<br>• **Response `201`:** `{ "user_id": "...", "username": "...", "starter_assigned": false }` (`400` dati non validi, `409` username già in uso). |
| `POST` | `/api/auth/register-with-starter` *(Opzione A per US-08)* | `POST /register-with-starter` | Pubblica | **US-01**, **US-06**, **US-08** | **Registrazione con scelta contestuale del mazzo iniziale (`Right` o `Left`).**<br>• **Body:** `{ "username": "...", "password": "...", "starter_pack": "Right" \| "Left" }`<br>• **Logica:** Crea l'account su `auth.db` e invoca internamente `game-core` (`POST /internal/collections/{user_id}/starter`) per assegnare le 5 carte iniziali.<br>• **Response `201`:** `{ "user_id": "...", "username": "...", "starter_pack": "Right", "initial_cards_count": 5 }`. |
| `GET` | `/api/auth/register/check-username` | `GET /check-username?username=...` | Pubblica | **US-01** | **Controllo disponibilità username su `auth.db`.**<br>• **Response `200`:** `{ "available": true \| false }`. |
| `POST` | `/api/auth/login`<br>*(alias OAuth2 `/api/auth/token`)* | `POST /login`<br>`POST /token` | Pubblica | **US-02**, **US-03**, **US-05** | **Login giocatore (OAuth2 Password Flow).**<br>• **Body:** `{ "username": "...", "password": "..." }` (o `application/x-www-form-urlencoded` su `/token`).<br>• **Logica:** Verifica credenziali su `auth.db` con `DUMMY_HASH` e `hmac.compare_digest` (anti-timing), emette JWT `RS256` (`iss`, `aud`, `sub`, `iat`, `exp`, `jti`, `roles`).<br>• **Response `200`:** `{ "access_token": "<JWT>", "token_type": "Bearer", "expires_in": 3600, "is_first_login": true \| false }` (`401` credenziali errate). |
| `POST` | `/api/auth/logout` | `POST /logout` | 🔒 JWT | **US-05** | **Logout e revoca del token JWT.**<br>• **Logica:** Inserisce il `jti` e la scadenza nella tabella SQLite `revoked_tokens` di `auth.db`.<br>• **Response `200`:** `{ "message": "Session terminated" }`. |
| `POST` | `/api/auth/refresh` | `POST /refresh` | 🔒 JWT | **US-05** | **Rinnovo del token JWT prima della scadenza** (se scaduto o revocato restituisce `401` forzando nuovo login come richiesto da **US-05**). |
| `GET` | `/api/auth/session` | `GET /session` | 🔒 JWT | **US-03**, **US-05** | **Verifica sessione attiva e dati base dell'utente autenticato.**<br>• **Response `200`:** `{ "user_id": "...", "username": "...", "roles": ["player"] }`. |
| `GET` | `/api/auth/profile` | `GET /profile` | 🔒 JWT | **US-03**, **US-04** | **Visualizza i dati del profilo del giocatore (nome, avatar).**<br>• **Response `200`:** `{ "user_id": "...", "username": "...", "display_name": "...", "avatar_url": "..." }`. |
| `PATCH` | `/api/auth/profile/name` | `PATCH /profile/name` | 🔒 JWT | **US-04** | **Aggiorna il nome visualizzato del giocatore.**<br>• **Body:** `{ "display_name": "..." }`<br>• **Response `200`:** `{ "display_name": "..." }`. |
| `PUT` | `/api/auth/profile/avatar` | `PUT /profile/avatar` | 🔒 JWT | **US-04** | **Carica o aggiorna l'immagine profilo del giocatore.**<br>• **Body:** `multipart/form-data` (file immagine).<br>• **Validazione (AC US-04):** Controlla formato consentito (`png`, `jpg`, `webp`) e dimensione massima.<br>• **Response `200`:** `{ "avatar_url": "..." }` (`400`/`413`/`415` se formato o dimensione non validi). |
| `GET` | `/api/auth/profile/avatar` | `GET /profile/avatar` | 🔒 JWT | **US-04** | **Recupera l'immagine profilo del giocatore loggato.** |

---

### Microservizio 3: `game-core` (`gamelogic/game_fsm + collection + teams` — `SQLite: game_core.db`)
Gestisce il catalogo generale delle 21 carte (20 dittatori regolari bilanciati `10 DX / 10 SX` + 1 carta speciale finale neutrale **Gabibbo**) (**US-10, US-11**), la collezione personale (**US-09**), lo starter pack `Right`/`Left` di 5 carte `Level 1` (**US-06, US-08**), l'estrazione delle carte premio (**US-12**), la gestione e validazione del team da 5 carte (**US-14..16**) e la logica pura / macchina a stati finiti di combattimento (`game_fsm`, invocata da `battle` tramite rotte interne).

#### 3.A Rotte Catalogue & Collection
| Metodo | Rotta `api-gtw` | Rotta Interna `game-core` | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `GET` | `/api/catalogue/cards` | `GET /catalogue/cards` | 🔒 JWT *(o Pubblica)* | **US-10** | **Sfoglia tutte le 21 carte presenti nel catalogo del gioco (20 regolari + Gabibbo finale).**<br>• **Query opzionali:** `?faction=Right\|Left&level=1\|2\|3`<br>• **Response `200`:** `[ { "card_id": "...", "name": "...", "faction": "Right" \| "Left" \| "Neutral", "level": 1\|2\|3, "country": "...", "image_url": "..." } ]`. |
| `GET` | `/api/catalogue/cards/{card_id}` | `GET /catalogue/cards/{card_id}` | 🔒 JWT *(o Pubblica)* | **US-11** | **Visualizza tutti i campi e le statistiche di una singola carta.**<br>• **Response `200`:** `{ "card_id": "...", "name": "...", "faction": "Right" \| "Left", "level": 3, "hp": 95, "attack": 90, "defense": 85, "charisma": 15, "country": "Germania", "passive_ability": "Propaganda Radiofonica", "image_url": "..." }` (`404` se inesistente). |
| `GET` | `/api/catalogue/cards/{card_id}/image` | `GET /catalogue/cards/{card_id}/image` | Pubblica / JWT | **US-11** | **Restituisce il file immagine JPEG della carta** da `cards/img/`. |
| `GET` | `/api/catalogue/starter-packs` | `GET /catalogue/starter-packs` | 🔒 JWT | **US-06**, **US-08** | **Anteprima dei due team iniziali (`Right` e `Left`) prima della scelta.**<br>• **Response `200`:** `{ "Right": [ ...5 cards... ], "Left": [ ...5 cards... ] }`. |
| `POST` | `/api/collection/starter-pack` *(Opzione B per US-08 & US-06)* | `POST /collection/starter-pack` | 🔒 JWT | **US-06**, **US-08** | **Scelta del mazzo iniziale (`Right` o `Left`) al primo login.**<br>• **Body:** `{ "faction": "Right" \| "Left" }`<br>• **Response `201`:** `{ "message": "Starter cards assigned", "faction_chosen": "Right", "cards": [ ...5 cards... ] }` (`409 Conflict` se già riscattato). |
| `POST` | `/api/collection/starter-random` *(Alternativa solo US-06)* | `POST /collection/starter-random` | 🔒 JWT | **US-06** | **Assegnazione automatica di 5 carte iniziali senza scelta fazione** (utile per testare **US-06** indipendentemente da **US-08**). |
| `GET` | `/api/collection/cards` | `GET /collection/cards` | 🔒 JWT | **US-09** | **Visualizza tutte e sole le carte possedute dal giocatore.**<br>• **Response `200`:** `{ "total_owned": 5, "starter_claimed": true, "cards": [ ... ] }`. |
| `GET` | `/api/collection/cards/{card_id}` | `GET /collection/cards/{card_id}` | 🔒 JWT | **US-09**, **US-11** | **Dettagli di una specifica carta posseduta** (`404` se non posseduta). |

#### 3.B Rotte Team Management
| Metodo | Rotta `api-gtw` | Rotta Interna `game-core` | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `GET` | `/api/team` | `GET /team` | 🔒 JWT | **US-03**, **US-14** | **Recupera il team attualmente configurato dal giocatore.**<br>• **Response `200`:** `{ "user_id": "...", "cards": [ ... ], "count": 5, "is_valid": true }`. |
| `POST` | `/api/team` | `POST /team` | 🔒 JWT | **US-14**, **US-16** | **Crea o imposta il team con 5 carte possedute senza duplicati.**<br>• **Body:** `{ "card_ids": ["c1", "c2", "c3", "c4", "c5"] }`<br>• **Response `201`:** Team salvato su `game_core.db` (`400` se count $\ne 5$, duplicati o carte non possedute). |
| `PUT` | `/api/team/cards/replace` | `PUT /team/cards/replace` | 🔒 JWT | **US-15** | **Sostituisce una carta esistente nel team con un'altra posseduta.**<br>• **Body:** `{ "old_card_id": "c2", "new_card_id": "c8" }`<br>• **Response `200`:** Team aggiornato (`400` se `new_card_id` non posseduta o già presente, `404` se `old_card_id` assente nel team). |
| `POST` | `/api/team/cards/add` | `POST /team/cards/add` | 🔒 JWT | **US-14**, **US-15** | **Aggiunge una singola carta posseduta al team** (fino a max 5 carte).<br>• **Body:** `{ "card_id": "c8" }`<br>• **Response `200`:** Team aggiornato. |
| `DELETE` | `/api/team/cards/{card_id}` | `DELETE /team/cards/{card_id}` | 🔒 JWT | **US-15** | **Rimuove una singola carta dal team** (`is_valid` diventa `false` finché non torna a 5). |
| `GET` | `/api/team/validate` | `GET /team/validate` | 🔒 JWT | **US-16** | **Controlla la validità del team attuale rispetto alle regole di gioco.**<br>• **Response `200` (Valido):** `{ "is_valid": true, "card_count": 5, "required_cards": 5, "reason": null }`<br>• **Response `200` / `422` (Non valido):** `{ "is_valid": false, "card_count": 4, "required_cards": 5, "reason": "The team is not valid: exactly 5 owned cards are required." }`. |

---

### Microservizio 4: `battle` (`encounter session + history` — `SQLite: battle.db`)
Orchestra gli scontri PvE a turni (**US-17..22**) salvando lo stato su `battle.db` a ogni turno per garantire il **crash recovery** (**US-25**), delegando a `game-core` la validazione del team, i passi della macchina a stati `game_fsm` e l'assegnazione delle carte premio; gestisce inoltre il registro immutabile dello storico e le statistiche match/giocatore (**US-23, US-24**).

#### 4.A Rotte Encounters
| Metodo | Rotta `api-gtw` | Rotta Interna `battle` | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `GET` | `/api/encounters/available` | `GET /encounters/available` | 🔒 JWT | **US-17** | **Elenca gli scontri PvE disponibili e relative caratteristiche.**<br>• **Response `200`:** `[ { "encounter_template_id": "enc_1", "difficulty": "Easy"\|"Medium"\|"Hard", "opponent_team": [ ...5 cards... ], "possible_reward": { "description": "...", "rarity_chances": { ... } }, "escape_probability": 0.5 } ]`. |
| `GET` | `/api/encounters/available/{template_id}` | `GET /encounters/available/{template_id}` | 🔒 JWT | **US-17** | **Dettaglio di un singolo scontro disponibile prima di iniziarlo.** |
| `POST` | `/api/encounters/start` | `POST /encounters/start` | 🔒 JWT | **US-18** | **Inizia uno scontro schierando 3 carte in campo e 2 in riserva (`3 + 2` valido sia per il giocatore sia per l'IA avversaria).**<br>• **Body:** `{ "encounter_template_id": "enc_1", "field_card_ids": ["c1", "c2", "c3"] }`<br>• **Logica:** Verifica assenza di scontri attivi (`409` se presente), valida il team su `game-core` (`GET /internal/teams/{uid}/validate-for-battle`), inizializza la FSM via `POST /internal/fsm/init` e persiste su `battle.db`.<br>• **Response `201`:** Stato iniziale (`encounter_id`, `fsm_state`: `"PlayerTurn"`, `player_field`: 3 carte, `player_reserve`: 2 carte, `opponent_cards`: 5 carte schierate `3 + 2` con HP). |
| `GET` | `/api/encounters/active` | `GET /encounters/active` | 🔒 JWT | **US-03**, **US-25** | **Recupera l'eventuale scontro attivo per crash recovery.**<br>• **Response `200`:** Stato completo dell'ultimo turno persistito (`404` se nessuno scontro attivo). |
| `GET` | `/api/encounters/{encounter_id}/state` | `GET /encounters/{encounter_id}/state` | 🔒 JWT | **US-18**, **US-25** | **Stato aggiornato di uno specifico scontro** (`fsm_state`, HP campo/riserva, HP avversari, coda sostituzioni). |
| `POST` | `/api/encounters/{encounter_id}/attack` | `POST /encounters/{encounter_id}/attack` | 🔒 JWT | **US-19**, **US-22**, **US-12** | **Azione `ATTACK` durante il turno del giocatore.**<br>• **Body:** `{ "attacker_card_id": "c1", "target_opponent_card_id": "opp_2" }`<br>• **Logica:** Invia stato + azione `ATTACK` a `game-core` (`POST /internal/fsm/step`). Se l'esito è `win` (tutte le 5 carte avversarie a `0 HP`), richiede a `game-core` la carta premio (`POST /internal/collections/{uid}/reward`) e salva atomicamente risultato e statistiche nello storico su `battle.db`. Se lo scontro continua, persiste il nuovo stato su `battle.db`.<br>• **Response `200`:** Stato aggiornato, `fsm_state`, log del turno ed eventuale `outcome`/`reward_card`. |
| `POST` | `/api/encounters/{encounter_id}/swap` | `POST /encounters/{encounter_id}/swap` | 🔒 JWT | **US-22** | **Azione `SWAP_CARD` tra una carta in campo e una in riserva.**<br>• **Body:** `{ "field_card_id": "c1", "reserve_card_id": "c4" }`<br>• **Logica:** Delega lo step `SWAP_CARD` a `game-core` (`POST /internal/fsm/step`) e persiste lo stato su `battle.db`. |
| `POST` | `/api/encounters/{encounter_id}/choose-card` | `POST /encounters/{encounter_id}/choose-card` | 🔒 JWT | **US-18**, **US-22**, **US-25** | **Azione `CHOOSE_CARD` nello stato `WaitReplacement` dopo un KO.**<br>• **Body:** `{ "reserve_card_id": "c4" }`<br>• **Logica:** Delega a `game-core` il subentro della carta dalla riserva al campo secondo `game_fsm` e salva su `battle.db`. |
| `POST` | `/api/encounters/{encounter_id}/escape` | `POST /encounters/{encounter_id}/escape` | 🔒 JWT | **US-21**, **US-22** | **Azione di Fuga / Abbandono (`escape` / `ABANDON`).**<br>• **Logica:** Delega a `game-core` la valutazione della probabilità di fuga: se riesce (o se `abandon=true`), chiude lo scontro su `battle.db` e lo registra in `history`; se fallisce, passa il turno all'avversario.<br>• **Response `200`:** `{ "escaped": true \| false, "status": "completed" \| "in_progress", ... }`. |
| `GET` | `/api/encounters/{encounter_id}/result` | `GET /encounters/{encounter_id}/result` | 🔒 JWT | **US-20** | **Visualizza l'esito finale di uno scontro concluso.**<br>• **Response `200`:** `{ "encounter_id": "...", "outcome": "win" \| "loss" \| "escaped", "team_used": [ ...5 cards... ], "reward_card": { ... } \| null }` (`400` se ancora in corso). |

#### 4.B Rotte History & Player Statistics
| Metodo | Rotta `api-gtw` | Rotta Interna `battle` | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `GET` | `/api/history/encounters` | `GET /history/encounters` | 🔒 JWT | **US-23** | **Lista di tutti gli scontri completati dal giocatore.**<br>• **Response `200`:** `[ { "encounter_id": "...", "date": "2026-11-30T10:30:00Z", "outcome": "win" \| "loss" \| "escaped", "difficulty": "Hard" } ]`. |
| `GET` | `/api/history/encounters/{encounter_id}` | `GET /history/encounters/{encounter_id}` | 🔒 JWT | **US-24** | **Dettagli e statistiche di un singolo scontro passato.**<br>• **Response `200`:** `{ "encounter_id": "...", "date": "...", "outcome": "win", "difficulty": "Hard", "team_used": [ ... ], "opponent_team": [ ... ], "statistics": { "turns_played": 7, "total_damage_dealt": 450, "total_damage_taken": 180, "cards_knocked_out": 5, "player_cards_lost": 1 }, "reward_card": { ... } }`. |
| `GET` | `/api/history/stats` | `GET /history/stats` | 🔒 JWT | **US-23**, **US-24** | **Contatori aggregati del profilo giocatore** (`total_encounters`, `wins`, `losses`, `successful_escapes`). |

---

### Microservizio 5: `log-service` (`Centralized Audit & Event Logging` — `PostgreSQL: postgres-logs`)
Raccoglie e rende consultabili i log di sicurezza, audit di dominio ed errori applicativi su database PostgreSQL dedicato in TLS.

| Metodo | Rotta `api-gtw` | Rotta Interna `log-service` | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `GET` | `/api/logs` | `GET /logs` | 🔒 JWT *(ruolo `admin`)* | *Observability & Security* | **Consultazione filtrata degli eventi di audit/log su PostgreSQL.**<br>• **Query opzionali:** `?service=auth&level=WARN&user_id=...&limit=100`<br>• **Response `200`:** `[ { "log_id": "...", "timestamp": "...", "service": "auth", "level": "INFO", "event_type": "LOGIN_SUCCESS", "user_id": "...", "trace_id": "..." } ]`. |

---

## 3. Rotte Interne (Backend-to-Backend, NON esposte su `api-gtw`)

Queste rotte sono accessibili **esclusivamente all'interno della rete Docker Compose** su HTTPS TLS tra i 5 microservizi. Tutte le chiamate sincrone usano `common/https_client.py` (timeout espliciti + Circuit Breaker); l'invio dei log verso `log-service` usa `FastAPI BackgroundTasks` non bloccante.

### A. Comunicazione di Dominio & Audit tra i 5 Microservizi

| Metodo | Destinatario | Rotta Interna | Chiamato da | User Story | Descrizione |
| :--- | :--- | :--- | :--- | :---: | :--- |
| `POST` | `2. auth` | `/internal/auth/introspect` | `1. api-gtw` *(opzionale / logout strict)* | **US-05** | Verifica che il `jti` del token JWT non sia stato revocato nella tabella SQLite `revoked_tokens`. |
| `POST` | `3. game-core` | `/internal/collections/{user_id}/starter` | `2. auth` | **US-06**, **US-08** | Assegna le 5 carte iniziali (`Right` o `Left`) all'utente `{user_id}` appena registrato tramite `register-with-starter`. |
| `GET` | `3. game-core` | `/internal/teams/{user_id}/validate-for-battle` | `4. battle` | **US-16**, **US-18** | Verifica su `game_core.db` che il team del giocatore `{user_id}` sia valido (5 carte possedute) e restituisce statistiche e abilità complete delle 5 carte. |
| `POST` | `3. game-core` | `/internal/fsm/init` | `4. battle` | **US-18** | Esegue la transizione iniziale `[*] -> Setup -> PlayerTurn` di `game_fsm`, schierando 3 carte in campo + 2 in riserva contro il team avversario. |
| `POST` | `3. game-core` | `/internal/fsm/step` | `4. battle` | **US-19**, **US-21**, **US-22** | Applica in modo puro la transizione `game_fsm` richiesta (`ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, `ESCAPE`/`ABANDON`), calcola danni, bonus `Carisma`, abilità passive `Level 3`, coda sostituzioni `CheckReplacements`/`WaitReplacement`, mossa IA avversaria e condizione `CheckWin`, restituendo il nuovo stato serializzato a `battle`. |
| `POST` | `3. game-core` | `/internal/collections/{user_id}/reward` | `4. battle` | **US-12**, **US-25** | Estrae una carta premio con probabilità di rarità pesata sulla `difficulty` dello scontro vinto (`AssignReward`) e la salva nella collezione di `{user_id}` su `game_core.db`. |
| `POST` | `5. log-service` | `/internal/logs` | `1. api-gtw`, `2. auth`, `3. game-core`, `4. battle` | *Security & Debug* | Riceve via `BackgroundTasks` eventi strutturati JSON `{ timestamp, service, level, event_type, user_id, trace_id, payload }`, li sanitizza contro log injection (CWE-117), cifra con `Fernet` i dettagli sensibili e li salva su `postgres-logs`. |
| `GET` | `5. log-service` | `/internal/logs` | `5. log-service` / admin interno | *Observability* | Query interna sui log persistiti in PostgreSQL. |

---

### B. Healthcheck (Tutti i 5 Microservizi)

| Metodo | Rotta | Descrizione |
| :--- | :--- | :--- |
| `GET` | `/health` | Restituisce `200 OK` `{ "status": "healthy", "service": "<service_name>" }` (verificando anche la connettività al rispettivo SQLite dedicato o a `postgres-logs`) per Docker Compose e monitoraggio. |

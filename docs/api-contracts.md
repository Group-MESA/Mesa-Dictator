# Monster Tamers — Architettura, Compiti Microservizi & Contratti REST

Documento di specifica tecnica condivisa del **Gruppo MESA** (Mario Stabile, Enrico Fiasco, Simone Infantino, Antonio Tamborrino) per l'implementazione uniforme dei microservizi, dei contratti REST/OpenAPI e della suite di testing.

---

## 1. Mappa Architetturale & Flusso Dati

```text
+--------------------+         HTTPS (:8443)         +--------------------+
|     Frontend       | ----------------------------> |    API Gateway     |
| (SvelteKit 5,      |                               |    (Antonio)       |
|  container fuori   |                               |  Stateless + JWT   |
|  da Compose net)   |                               |  + Rate Limiting   |
+--------------------+                               +--------------------+
                                                        |   |    |    |   \
          +---------------------------------------------+   |    |    |    +------------------+
          |                                                 |    |    |                       |
          v                                                 v    |    v                       v
+--------------------+     HTTPS (verify + BF)     +--------------------+     HTTPS    +--------------------+
|   Registration     | <-------------------------- |       Login        |              |       Logger       |
|     (Simone)       |                             |      (Simone)      |              |      (Mario)       |
| SQLite + Redis     |                             | Redis (sessions +  |              |      MongoDB       |
| (users, Argon2id,  |                             |  jti blacklist +   | <---(logs)---+ (audit events)     |
|  Fernet email, BF) |                             |  BF cache, RS256)  |  ^  ^  ^     +--------------------+
+--------------------+                             +--------------------+  |  |  |
          |                                                                |  |  +---(logs)----+
          +-------------------(logs)---------------------------------------+  |                |
                                                                              |                |
                                                   +--------------------+     |                |
                                                   |    Cards & Team    | ----+                |
                                                   |      (Enrico)      |                      |
                                                   | SQLite + avatars   |                      |
                                                   | (catalog, owned,   |                      |
                                                   |  teams, profile)   |                      |
                                                   +--------------------+                      |
                                                              ^                                |
                                                              | HTTPS (get team / grant reward)|
                                                              |                                |
                                                   +--------------------+                      |
                                                   |       Duels        | ---------------------+
                                                   |      (Enrico)      |
                                                   | Redis (active FSM) |
                                                   | SQLite (history)   |
                                                   +--------------------+
```

### Verifica Anti-Smells
- **Nessun Shared Database**: `registration` (SQLite + Redis), `login` (Redis), `cards_team` (SQLite), `duels` (Redis + SQLite), `logger` (MongoDB) possiedono datastore completamente separati.
- **Nessuna Dipendenza Ciclica**: tutte le chiamate inter-servizio formano un grafo aciclico diretto (`gateway -> servizi`, `login -> registration`, `duels -> cards_team`, `servizi -> logger`).
- **Endpoint-based Interaction**: unico smell tollerato dai requisiti ufficiali (`functional_requirements_updated.pdf`).

---

## 2. Tracciamento User Stories → Microservizi → Endpoint

| ID | Priorità | Stato | Microservizi | Endpoint Principali (Gateway) | Note & Criteri Chiave |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **US-01** | RED | Obbligatoria | `gateway`, `registration` | `POST /api/v1/auth/register` | Crea account, hash Argon2id+pepper, cifra `email`, aggiorna Bloom Filter. |
| **US-02** | RED | Obbligatoria | `gateway`, `login`, `registration` | `POST /api/v1/auth/token` | OAuth2 Password Grant (`username`, `password`), BF check, JWT `RS256`. |
| **US-03** | RED | Obbligatoria | `gateway`, `cards_team`, `duels` | `GET /api/v1/player/profile`, `GET /api/v1/duels/active` | Ripristino collezione, fazione, team e partita salvata al login. |
| **US-04** | GREEN | Bonus (Implementata) | `gateway`, `cards_team` | `PUT /api/v1/player/avatar`, `GET /api/v1/player/avatar` | Upload avatar PNG/JPEG max 2 MiB con controllo magic bytes. |
| **US-05** | YELLOW | Obbligatoria | `gateway`, `login`, tutti | Tutti i protetti + `POST /api/v1/auth/logout` | Token scaduto/invalido/revocato su Redis -> `401 Unauthorized`. |
| **US-06** | YELLOW | Obbligatoria | `gateway`, `cards_team` | `POST /api/v1/player/initialize` | Assegna 5 carte casuali di Livello 1 al nuovo player (idempotente). |
| **US-07** | GREEN | Not Supported | - | - | Dichiarata Not Supported nel backlog del gruppo. |
| **US-08** | GREEN | Bonus (Implementata) | `gateway`, `cards_team` | `POST /api/v1/player/initialize` | Scelta fazione `DX` (+5% ATK) o `SX` (+5% DEF), irreversibile. |
| **US-09** | RED | Obbligatoria | `gateway`, `cards_team` | `GET /api/v1/collection` | Restituisce solo le carte possedute dal player autenticato (`sub`). |
| **US-10** | RED | Obbligatoria | `gateway`, `cards_team` | `GET /api/v1/cards` | Restituisce tutte le 20 carte del catalogo ufficiale. |
| **US-11** | RED | Obbligatoria | `gateway`, `cards_team` | `GET /api/v1/cards/{card_id}`, `GET /api/v1/cards/{card_id}/image` | Dettagli completi (stats, fazione, passiva) e immagine JPEG. |
| **US-12** | RED | Obbligatoria | `duels`, `cards_team` | `POST /api/v1/duels/{duel_id}/action` | A fine vittoria, `duels` assegna reward chiamando `cards_team` internamente. |
| **US-13** | GREEN | Not Supported | - | - | Dichiarata Not Supported nel backlog del gruppo. |
| **US-14** | RED | Obbligatoria | `gateway`, `cards_team` | `PUT /api/v1/team` | Crea/salva il team con 5 carte possedute (validando possesso e unicità/regole). |
| **US-15** | RED | Obbligatoria | `gateway`, `cards_team` | `PUT /api/v1/team` / `PATCH /api/v1/team/swap` | Sostituisce una carta nel team con un'altra carta posseduta. |
| **US-16** | RED | Obbligatoria | `gateway`, `cards_team` | `POST /api/v1/team/validate`, `PUT /api/v1/team` | Verifica esattamente 5 carte possedute e fornisce motivo esplicito se invalido. |
| **US-17** | RED | Obbligatoria | `gateway`, `duels` | `GET /api/v1/encounters` | Lista encounter con difficoltà, team avversario, drop rate reward, escape prob. |
| **US-18** | RED | Obbligatoria | `gateway`, `duels`, `cards_team` | `POST /api/v1/duels` | Avvia duello scegliendo encounter + 3 carte in campo + 2 in riserva dal team valido. |
| **US-19** | RED | Obbligatoria | `duels` | `POST /api/v1/duels/{duel_id}/action` | Vittoria immediata quando tutte e 5 le carte avversarie raggiungono 0 HP. |
| **US-20** | RED | Obbligatoria | `gateway`, `duels` | `GET /api/v1/duels/{duel_id}` | Mostra esito finale, team utilizzato e reward ottenuto. |
| **US-21** | GREEN | Bonus (Implementata) | `gateway`, `duels` | `POST /api/v1/duels/{duel_id}/action` (`ABANDON`) | Permette la fuga; chiude l'encounter come sconfitta (`loss` / `escaped`). |
| **US-22** | GREEN | Bonus (Implementata) | `gateway`, `duels` | `POST /api/v1/duels/{duel_id}/action` (`ATTACK`/`SWAP_CARD`/`ABANDON`) | Applica azione del turno e passa all'AI avversaria (o replacement). |
| **US-23** | RED | Obbligatoria | `gateway`, `duels` | `GET /api/v1/duels/history` | Lista degli encounter completati con data, difficoltà e risultato. |
| **US-24** | RED | Obbligatoria | `gateway`, `duels` | `GET /api/v1/duels/history/{duel_id}` | Dettaglio completo (turni, team usato, danni, reward, esito). |
| **US-25** | YELLOW | Obbligatoria | `duels` (Redis + SQLite), `cards_team` | `GET /api/v1/duels/active` | Stato duello persistito ad ogni turno su Redis; riprendibile dopo disconnessione. |
| **US-26** | GREEN | Not Supported | - | - | Dichiarata Not Supported nel backlog del gruppo. |
| **US-27** | GREEN | Not Supported | - | - | Dichiarata Not Supported nel backlog del gruppo. |
| **US-28** | RED | Obbligatoria | `frontend` + `gateway` | Container SvelteKit standalone (`localhost:4173`) | UI minimale collegata esclusivamente al Gateway HTTPS su `localhost:8443`. |

---

## 3. Regole di Gioco Ufficiali (per `cards_team` e `duels`)

### 3.1 Catalogo, Fazione & Team
- Il catalogo ufficiale risiede in `cards/catalog.json` (**20 carte**: 10 Lv.1, 6 Lv.2, 4 Lv.3; 10 `DX` e 10 `SX`).
- **Inizializzazione Player (`US-06`, `US-08`)**: al primo accesso post-registrazione, il player sceglie la propria fazione (`DX` o `SX`) e riceve automaticamente **5 carte distinte casuali di Livello 1** (anche miste DX/SX). Se il player possiede copie multiple (es. ottenute come reward), può avere più istanze o si può gestire la collezione per `owned_card_id` (UUID dell'istanza posseduta legata a `card_id`) così anche eventuali doppioni sono gestiti in modo pulito e univoco nel team!
  - *Scelta raccomandata per la collezione*: ogni carta posseduta ha un `instance_id` (UUID) + `card_id` (es. `pinochet`). In questo modo il team contiene 5 `instance_id` distinti appartenenti all'utente, evitando ambiguità in battaglia quando due istanze hanno HP diversi.
- **Validazione Team (`US-14`, `US-15`, `US-16`)**:
  - Deve contenere **esattamente 5 `instance_id` distinti**, tutti di proprietà dell'utente autenticato (`sub`).
  - Se `len != 5`: errore `422` `INVALID_TEAM_SIZE` con messaggio esplicito sul numero richiesto (`5`).

### 3.2 Statistiche & Formula di Combattimento
Ogni carta schierata in campo ha statistiche effettive calcolate così:
1. **Bonus Fazione del Player (`US-08`)**:
   - Se player è `DX`: `+5%` su `attack` delle sue carte.
   - Se player è `SX`: `+5%` su `defense` delle sue carte.
2. **Bonus Carisma di Squadra**:
   - Si sommano i `charisma_pct` di tutte le **carte attualmente vive in campo** (max 3 carte attive per lato), ottenendo `team_charisma_pct`.
   - `ATK_eff = attack * (1 + (team_charisma_pct + faction_atk_bonus + passive_atk_bonus) / 100)`
   - `DEF_eff = defense * (1 + (team_charisma_pct + faction_def_bonus + passive_def_bonus) / 100)`
3. **Passive Uniche Livello 3**:
   - `Adolf Hitler` (`PROPAGANDA_RADIOFONICA`): `+10%` ATK a tutte le carte alleate in campo mentre è vivo in campo.
   - `Benito Mussolini` (`FASCIO_LITTORIO`): `+10%` DEF a tutte le carte alleate in campo mentre è vivo in campo.
   - `Iosif Stalin` (`ORDINE_227`): se i suoi HP scendono $\le 50\%$ di `max_hp`, riceve `+15%` ATK personale.
   - `Mao Zedong` (`GUERRA_DI_POPOLO`): a fine turno del proprietario, se vivo in campo, cura `+5 HP` (fino a `max_hp`) alla carta alleata in campo con meno HP.
4. **Danno di un Attacco**:
   ```python
   damage = max(1, round(attacker_atk_eff - defender_def_eff * 0.5))
   ```
   Gli HP del bersaglio scendono di `damage` (minimo `0`).

### 3.3 Macchina a Stati del Duello (`game_fsm.txt`)
Stati ufficiali:
`Setup` $\xrightarrow{\text{INIT\_DONE}}$ `PlayerTurn` $\rightarrow$ (`ResolveCombat` / `CheckWin` / `CheckReplacements` / `WaitReplacement` / `SwitchTurn`) $\rightarrow$ `AssignReward` $\rightarrow$ `GameOver`

- **Avvio (`POST /duels`)**: il player invia `encounter_id`, 3 `instance_id` in campo (`active_ids`) e 2 `instance_id` in panchina (`reserve_ids`), che devono formare esattamente il suo team valido da 5 carte.
- **Azioni in `PlayerTurn` (`US-22`)**:
  - `ATTACK`: sceglie `attacker_instance_id` (propria carta viva in campo) e `target_enemy_slot` (carta avversaria viva in campo). Applica il danno; verifica sconfitta nemico (`CheckWin`); se il nemico ha ancora carte vive e ha perso una carta in campo con riserve disponibili, l'AI promuove automaticamente una riserva; poi turno dell'AI (`SwitchTurn`), che attacca con la sua carta viva a maggior ATK la carta player viva con meno HP (o se il player ha subito un KO in campo ed ha riserve vive, entra in `WaitReplacement`).
  - `SWAP_CARD`: sostituisce una carta viva in campo con una viva in panchina (consuma il turno; poi attacca l'AI).
  - `ABANDON` (`US-21`): fuga volontaria. `escape_probability = 1.0`. L'incontro termina subito con `outcome = "escaped"` (conteggiato tra le sconfitte/fughe nelle statistiche, nessun reward).
- **Stato `WaitReplacement`**:
  - Quando una o più carte in campo del player scendono a `0 HP` durante il turno AI ma il player ha carte vive in riserva, `duels` entra in `WaitReplacement` (`pending_replacements > 0`).
  - Il player deve chiamare `POST /duels/{duel_id}/action` con `action = "CHOOSE_CARD"` e `reserve_instance_id` (sostituire ogni slot vuoto finché la coda è vuota o finiscono le riserve), oppure `ABANDON`.
- **Fine Partita (`US-19`, `US-12`)**:
  - **Vittoria**: tutte e 5 le carte avversarie a `0 HP` $\rightarrow$ `outcome = "win"`, assegnazione carta reward.
  - **Sconfitta**: tutte e 5 le carte del player a `0 HP` $\rightarrow$ `outcome = "loss"`, nessun reward.

### 3.4 Encounter Predefiniti & Drop Rate (`US-17`, `US-12`)
| `encounter_id` | Nome | Difficoltà | Team Avversario (5 carte) | Escape Prob. | Drop Rate Reward (solo in caso di vittoria) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `enc_easy_01` | Scaramuccia di Confine | `easy` | 5 carte Lv.1 | `1.0` | 85% Lv.1, 15% Lv.2, 0% Lv.3 |
| `enc_medium_01` | Crisi dei Missili | `medium` | 3 carte Lv.1 + 2 carte Lv.2 | `1.0` | 45% Lv.1, 45% Lv.2, 10% Lv.3 |
| `enc_hard_01` | Guerra Totale | `hard` | 1 Lv.1 + 2 Lv.2 + 2 Lv.3 | `1.0` | 15% Lv.1, 50% Lv.2, 35% Lv.3 |

---

## 4. Compiti e Contratti REST per Microservizio

Tutti gli endpoint sotto esposti sul **Gateway** hanno prefisso `/api/v1/...`. Gli endpoint **interni** sui singoli microservizi usano path puliti senza `/api/v1` (il Gateway fa rewrite del prefisso) e rispondono su HTTPS self-signed.

---

### 4.1 API Gateway (`src/backend/gateway` — Owner: **Antonio**)
- **Porta**: `8443` (HTTPS esposta su host `0.0.0.0:8443 -> localhost:8443`).
- **Compiti**:
  1. Unico punto di ingresso per `frontend`, Bruno integration e Locust.
  2. Validazione JWT `RS256` locale (`jwt_public.pem`) su tutte le rotte protette + verifica di revoca `jti` su `login` (`GET /internal/sessions/{jti}`). In caso di token mancante, scaduto o revocato $\rightarrow$ `401 Unauthorized` (US-05).
  3. Rate limiting (in-memory sliding window o token bucket per IP su `/api/v1/auth/*`, es. 20 req/min su register/token $\rightarrow$ `429 Too Many Requests`).
  4. Generazione/propagazione `X-Request-ID`, CORS ristretto all'origine del frontend (`https://localhost:4173` / `http://localhost:4173`), security headers (`X-Content-Type-Options`, `Strict-Transport-Security`).
  5. Forwarding streaming/binary per upload/download immagini (`avatar` e `cards/{id}/image`).
  6. Invio asincrono (fire-and-forget con timeout breve) degli eventi di audit HTTP critici a `logger`.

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
| `GET /api/v1/cards` | Pubblico (o JWT) | `cards_team` `GET /cards` |
| `GET /api/v1/cards/{card_id}` | Pubblico (o JWT) | `cards_team` `GET /cards/{card_id}` |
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
| `GET /api/v1/logs` | Bearer JWT | `logger` `GET /logs` (filtrati per `sub` dell'utente corrente) |

---

### 4.2 Registration Service (`src/backend/registration` — Owner: **Simone**)
- **Porta interna**: `8001` (HTTPS) | **Datastore**: `SQLite` (`db/registration.db`) + `Redis` (`registration-redis`).
- **Compiti**:
  1. Validazione input registrazione (`username` alfanumerico/underscore 3-24 char, `password` >= 8 char con complessità base, `email` opzionale formato valido).
  2. Controllo unicità `username` (e hash/HMAC `email` se usata per unicità).
  3. Hashing password con **Argon2id + PEPPER** (letto da secret/env).
  4. Cifratura `email` a riposo con **Fernet / AES-GCM** prima dell'inserimento in SQLite.
  5. Mantenimento di un **Bloom Filter** (bitarray in Redis / memoria ricostruito da SQLite all'avvio + aggiornato ad ogni registrazione) degli `username` esistenti, con numero di versione (`bf_version`).
  6. Endpoint interni protetti da `X-Internal-Service-Token` per esportare il Bloom Filter a `login` e verificare le credenziali quando il BF segnala possibile esistenza.
  7. Invio log eventi (`USER_REGISTERED`, `VERIFY_SUCCESS`, `VERIFY_FAILED`) a `logger`.

#### Endpoint `registration`
1. `GET /health` $\rightarrow$ `200 OK`
2. `POST /register` (Pubblico via Gateway — **US-01**)
   - **Body**:
     ```json
     {
       "username": "enrico_99",
       "password": "StrongPassword!123",
       "email": "enrico@example.com"
     }
     ```
     (`email` opzionale `null` o stringa valida).
   - **201 Created**:
     ```json
     {
       "user_id": "550e8400-e29b-41d4-a716-446655440000",
       "username": "enrico_99",
       "created_at": "2026-12-03T18:30:00Z"
     }
     ```
   - **Errori**: `409 Conflict` (`USERNAME_ALREADY_EXISTS`), `422 Unprocessable Entity` (`VALIDATION_ERROR`).
3. `GET /internal/bloom-filter` (Protetto `X-Internal-Service-Token`)
   - **200 OK**:
     ```json
     {
       "version": 12,
       "bit_size": 8192,
       "hash_count": 5,
       "salt": "mesa-bf-v1",
       "bitset_b64": "AAAAAQAA..."
     }
     ```
   - **Errori**: `401`/`403` se `X-Internal-Service-Token` mancante/errato.
4. `POST /internal/verify-credentials` (Protetto `X-Internal-Service-Token`)
   - **Body**: `{"username": "enrico_99", "password": "StrongPassword!123"}`
   - **200 OK**:
     ```json
     {
       "valid": true,
       "user_id": "550e8400-e29b-41d4-a716-446655440000",
       "username": "enrico_99"
     }
     ```
   - **401 Unauthorized**: `{"error": {"code": "INVALID_CREDENTIALS", "message": "Invalid username or password."}}` (anche se utente non esiste, tempo costante o fake Argon2 check anti-timing attack!).

---

### 4.3 Login Service (`src/backend/login` — Owner: **Simone**)
- **Porta interna**: `8002` (HTTPS) | **Datastore**: `Redis` (`login-redis`).
- **Compiti**:
  1. Carica e tiene in cache su `login-redis` il **Bloom Filter** scaricato da `registration` (`GET /internal/bloom-filter`).
  2. Gestisce `POST /token` conforme **OAuth2 Password Flow** (`application/x-www-form-urlencoded`, campi `username`, `password`, `grant_type="password"` opzionale).
     - Prima interroga il Bloom Filter locale/Redis:
       - Se il BF dice **sicuramente assente**: *prima* fa un eventuale check di staleness se il BF locale ha superato un breve TTL (es. 5s) oppure, per evitare falsi negativi su registrazioni nuovissime, se `bf_cache` è vecchio > 5s ricarica `GET /internal/bloom-filter`. Se ancora assente, rifiuta subito con `401` senza chiamare `POST /internal/verify-credentials` su `registration`!
       - Se il BF dice **forse presente**: chiama `registration` `POST /internal/verify-credentials`.
  3. Se valido: genera JWT `RS256` (con `secrets/jwt_private.pem`), salva sessione attiva `session:{jti}` su Redis con TTL = durata token (es. `1800` sec), e restituisce token OAuth2 standard.
  4. Gestisce `POST /logout`: revoca `jti` su Redis (`revoked:{jti}` con TTL residuo) $\rightarrow$ invalida immediatamente la sessione (`US-05`).
  5. Espone `GET /.well-known/jwks.json` (chiave pubblica RSA) e `GET /internal/sessions/{jti}` per verifica stato revoca dal Gateway.
  6. Invia log (`LOGIN_SUCCESS`, `LOGIN_FAILED_BF`, `LOGIN_FAILED_CRED`, `LOGOUT`) a `logger`.

#### Endpoint `login`
1. `GET /health` $\rightarrow$ `200 OK`
2. `POST /token` (Pubblico via Gateway — **US-02**)
   - **Content-Type**: `application/x-www-form-urlencoded` (`username`, `password`)
   - **200 OK**:
     ```json
     {
       "access_token": "eyJhbGciOiJSUzI1NiIs...",
       "token_type": "bearer",
       "expires_in": 1800
     }
     ```
   - **Errori**: `401 Unauthorized` (`INVALID_CREDENTIALS`), `422 Unprocessable Entity`.
3. `POST /logout` (Bearer JWT — **US-05**)
   - **200 OK**: `{"message": "Session revoked successfully."}`
   - **Errori**: `401 Unauthorized` (`TOKEN_INVALID_OR_EXPIRED`).
4. `GET /session` (Bearer JWT — **US-02 / US-05**)
   - **200 OK**: `{"user_id": "...", "username": "...", "jti": "...", "expires_at": "..."}`
   - **Errori**: `401 Unauthorized`.
5. `GET /.well-known/jwks.json` (Pubblico/Interno)
   - **200 OK**: JSON Web Key Set con la chiave pubblica `RS256`.
6. `GET /internal/sessions/{jti}` (Protetto `X-Internal-Service-Token`)
   - **200 OK**: `{"jti": "...", "active": true}` oppure `{"jti": "...", "active": false, "revoked": true}`

---

### 4.4 Cards & Team Service (`src/backend/cards_team` — Owner: **Enrico**)
- **Porta interna**: `8003` (HTTPS) | **Datastore**: `SQLite` (`db/cards_team.db`) + directory `avatars/` (dentro volume) + `cards/catalog.json` & `cards/img/` (montati read-only).
- **Compiti**:
  1. Espone catalogo carte (`US-10`, `US-11`) e immagini JPEG delle carte.
  2. Gestisce inizializzazione profilo player (`US-06`, `US-08`): scelta fazione (`DX`/`SX`) + assegnazione automatica di 5 carte distinte casuali di Livello 1 (idempotente: se già inizializzato restituisce `409`).
  3. Gestisce profilo player (`US-03`): fazione, numero carte possedute, storico acquisizioni carte, contatori statistiche encounters (totale, vittorie, sconfitte, fughe), URL avatar.
  4. Gestisce upload/download avatar (`US-04`): max 2 MiB, solo PNG/JPEG verificati tramite **magic bytes** (`\x89PNG` / `\xff\xd8\xff`), salvati con filename `<uuid>.png|jpg`.
  5. Gestisce collezione personale (`US-09`) e team (`US-14`, `US-15`, `US-16`): esattamente 5 `instance_id` posseduti distinti.
  6. Espone endpoint interni protetti da `X-Internal-Service-Token` per `duels`:
     - `GET /internal/players/{user_id}/battle-context`: restituisce fazione del player + team valido (le 5 carte con stats complete). Se team non valido/mancante $\rightarrow$ `409`/`422`.
     - `POST /internal/players/{user_id}/rewards`: riceve esito incontro (`win`/`loss`/`escaped`) e `reward_card_id` opzionale; aggiorna atomicamente in SQLite le statistiche player e aggiunge la nuova istanza alla collezione + storico carte.

#### Endpoint `cards_team`
1. `GET /health` $\rightarrow$ `200 OK`
2. `GET /cards` (Pubblico — **US-10**)
   - Query opzionali: `?level=1|2|3&faction=DX|SX`
   - **200 OK**: `{"count": 20, "cards": [ ... ]}`
3. `GET /cards/{card_id}` (Pubblico — **US-11**)
   - **200 OK**: oggetto carta completo da `catalog.json` + `"image_url": "/api/v1/cards/{card_id}/image"`
   - **404 Not Found**: `CARD_NOT_FOUND`
4. `GET /cards/{card_id}/image` (Pubblico — **US-11**)
   - **200 OK**: `image/jpeg` binary stream
   - **404 Not Found**
5. `POST /player/initialize` (Bearer JWT — **US-06, US-08**)
   - **Body**: `{"faction": "DX"}` (`"DX"` o `"SX"`)
   - **201 Created**:
     ```json
     {
       "user_id": "...",
       "username": "enrico_99",
       "faction": "DX",
       "starter_cards": [
         {"instance_id": "uuid-1", "card_id": "pinochet", "name": "Augusto Pinochet", "level": 1, "faction": "DX", "attack": 22, "defense": 18, "hp": 20, "charisma_pct": 3, "obtained_via": "starter"}
       ]
     }
     ```
   - **409 Conflict**: `PLAYER_ALREADY_INITIALIZED` | **422**: fazione invalida.
6. `GET /player/profile` (Bearer JWT — **US-03**)
   - **200 OK**:
     ```json
     {
       "user_id": "...",
       "username": "enrico_99",
       "initialized": true,
       "faction": "DX",
       "has_avatar": false,
       "owned_cards_count": 6,
       "stats": {
         "total_encounters": 3,
         "wins": 2,
         "losses": 0,
         "escapes": 1
       },
       "card_history": [
         {"instance_id": "uuid-1", "card_id": "pinochet", "obtained_via": "starter", "obtained_at": "..."}
       ]
     }
     ```
   - *(Se non ancora inizializzato, restituisce `200 OK` con `"initialized": false, "faction": null, ...` oppure `404` se preferite — `200` con `initialized: false` è comodissimo per il frontend al primo login!)*.
7. `PUT /player/avatar` (Bearer JWT, `multipart/form-data` campo `file` — **US-04**)
   - **200 OK**: `{"message": "Avatar updated.", "content_type": "image/png", "size_bytes": 12450}`
   - **400/415/413**: file mancante, magic bytes non PNG/JPEG, o > 2 MiB.
8. `GET /player/avatar` (Bearer JWT — **US-04**)
   - **200 OK**: binary image stream (`image/png` o `image/jpeg`) | **404 Not Found** (`AVATAR_NOT_SET`).
9. `GET /collection` (Bearer JWT — **US-09**)
   - **200 OK**: `{"owned_count": 5, "cards": [ ...istanze possedute con stats complete... ]}`
10. `GET /team` (Bearer JWT — **US-14**)
    - **200 OK**: `{"valid": true, "cards": [ ...5 istanze... ]}` (o `{"valid": false, "cards": []}` se non ancora creato).
11. `PUT /team` (Bearer JWT — **US-14, US-15, US-16**)
    - **Body**: `{"card_instance_ids": ["uuid-1", "uuid-2", "uuid-3", "uuid-4", "uuid-5"]}`
    - **200 OK**: `{"valid": true, "team": [ ...5 istanze... ]}`
    - **422 Unprocessable Entity**: `INVALID_TEAM_SIZE` (es. <5 o >5, o duplicati), **403 Forbidden**: `CARD_NOT_OWNED` (tentativo di usare carta altrui/inesistente!).
12. `PATCH /team/swap` (Bearer JWT — **US-15**)
    - **Body**: `{"remove_instance_id": "uuid-2", "add_instance_id": "uuid-6"}`
    - **200 OK**: team aggiornato | **422 / 403 / 404**.
13. `POST /team/validate` (Bearer JWT — **US-16**)
    - **Body**: `{"card_instance_ids": ["uuid-1", "..."]}`
    - **200 OK**: `{"valid": true, "reason": null}` oppure `{"valid": false, "reason": "Team must contain exactly 5 cards (received 3)."}` (Nota: per US-16 puoi anche restituire `200` su `/validate` oppure `422` su `PUT /team`: avere `/validate` che spiega il motivo + `PUT /team` che blocca con `422` copre ogni caso!).
14. `GET /internal/players/{user_id}/battle-context` (Protetto `X-Internal-Service-Token`)
    - **200 OK**: `{"user_id": "...", "faction": "DX", "team": [ ...5 carte complete... ]}`
    - **422**: `TEAM_NOT_VALID` / `PLAYER_NOT_INITIALIZED`
15. `POST /internal/players/{user_id}/rewards` (Protetto `X-Internal-Service-Token`)
    - **Body**: `{"outcome": "win"|"loss"|"escaped", "reward_card_id": "castro"|null, "duel_id": "duel-uuid"}`
    - **200 OK**: `{"awarded_instance": { ... } | null, "stats": { ... }}`

---

### 4.5 Duels Service (`src/backend/duels` — Owner: **Enrico**)
- **Porta interna**: `8004` (HTTPS) | **Datastore**: `Redis` (`duels-redis`) per stato attivo `duel:{duel_id}` + indice `active_duel:{user_id}` (`US-25`), e `SQLite` (`db/duels.db`) per storico encounter completati (`US-23`, `US-24`).
- **Compiti**:
  1. Espone la lista degli encounter configurati (`US-17`).
  2. Avvia un nuovo duello (`POST /duels` — **US-18**):
     - Controlla su Redis che l'utente non abbia già un duello attivo (`409 CONFLICT`).
     - Chiama `cards_team` (`GET /internal/players/{user_id}/battle-context`) per ottenere fazione e team valido del player.
     - Verifica che `active_instance_ids` (3) e `reserve_instance_ids` (2) siano esattamente una partizione delle 5 carte del team valido.
     - Inizializza la FSM (`Setup -> PlayerTurn`) su Redis (`TTL` lungo es. 24h o persistente fino a chiusura).
  3. Permette ripresa immediata dopo disconnessione (`GET /duels/active` — **US-25**).
  4. Esegue azioni di combattimento (`POST /duels/{duel_id}/action` — **US-19, US-21, US-22**), applicando le regole FSM (`ATTACK`, `SWAP_CARD`, `CHOOSE_CARD`, `ABANDON`).
  5. A partita terminata (`win`, `loss`, `escaped`):
     - Se `win`, estrae `reward_card_id` secondo il drop rate della difficoltà dell'encounter.
     - Chiama `cards_team` (`POST /internal/players/{user_id}/rewards`) per persistere premio e statistiche.
     - Salva il record finale in `SQLite` (`duels.db`), elimina lo stato attivo da Redis e invia log a `logger`.
  6. Espone storico e dettaglio encounter (`US-20`, `US-23`, `US-24`), filtrati rigorosamente per `user_id` dal JWT (`sub`).

#### Endpoint `duels`
1. `GET /health` $\rightarrow$ `200 OK`
2. `GET /encounters` (Bearer JWT — **US-17**)
   - **200 OK**:
     ```json
     {
       "encounters": [
         {
           "encounter_id": "enc_easy_01",
           "name": "Scaramuccia di Confine",
           "difficulty": "easy",
           "escape_probability": 1.0,
           "reward_rates": { "level_1": 0.85, "level_2": 0.15, "level_3": 0.0 },
           "opponent_team": [ ...5 carte preview con nome, livello, fazione, stats... ]
         }
       ]
     }
     ```
3. `POST /duels` (Bearer JWT — **US-18**)
   - **Body**:
     ```json
     {
       "encounter_id": "enc_easy_01",
       "active_instance_ids": ["uuid-1", "uuid-2", "uuid-3"],
       "reserve_instance_ids": ["uuid-4", "uuid-5"]
     }
     ```
   - **201 Created**: stato completo del duello (`duel_id`, `state: "PlayerTurn"`, `turn: 1`, `player_active`, `player_reserve`, `enemy_active`, `enemy_reserve`, `combat_log`).
   - **Errori**: `404` (`ENCOUNTER_NOT_FOUND`), `409` (`ACTIVE_DUEL_EXISTS`), `422` (`INVALID_DEPLOYMENT` o `TEAM_NOT_VALID`).
4. `GET /duels/active` (Bearer JWT — **US-25**)
   - **200 OK**: stato completo del duello attivo corrente | **404 Not Found** (`NO_ACTIVE_DUEL`).
5. `GET /duels/{duel_id}` (Bearer JWT — **US-20**)
   - Cerca prima su Redis (se attivo), altrimenti su SQLite (se concluso) verificando `owner_user_id == sub`.
   - **200 OK**: stato o risultato completo del duello | **403 / 404**.
6. `POST /duels/{duel_id}/action` (Bearer JWT — **US-19, US-21, US-22**)
   - **Body** (esempi per tipo azione):
     - Attacco: `{"action": "ATTACK", "attacker_instance_id": "uuid-1", "target_slot": 0}`
     - Sostituzione in turno: `{"action": "SWAP_CARD", "out_instance_id": "uuid-1", "in_instance_id": "uuid-4"}`
     - Sostituzione forzata in `WaitReplacement`: `{"action": "CHOOSE_CARD", "in_instance_id": "uuid-4"}`
     - Fuga: `{"action": "ABANDON"}`
   - **200 OK**: nuovo stato aggiornato (inclusi eventi del turno player + eventuale turno AI, `state`, e se `GameOver`: `outcome`, `reward_card`).
   - **Errori**: `400/422` (`INVALID_ACTION_FOR_STATE`, `CARD_KNOCKED_OUT`, `INVALID_TARGET`), `403` (`NOT_DUEL_OWNER`), `404` (`DUEL_NOT_FOUND`), `409` (`DUEL_ALREADY_FINISHED`).
7. `GET /duels/history` (Bearer JWT — **US-23**)
   - **200 OK**:
     ```json
     {
       "total": 2,
       "encounters": [
         {
           "duel_id": "...",
           "encounter_id": "enc_easy_01",
           "difficulty": "easy",
           "outcome": "win",
           "turns": 5,
           "reward_card_id": "castro",
           "started_at": "...",
           "ended_at": "..."
         }
       ]
     }
     ```
8. `GET /duels/history/{duel_id}` (Bearer JWT — **US-24**)
   - **200 OK**: dettaglio completo (team schierato, statistiche danno inflitto/subito, turni, esito, reward) | **403 / 404**.

---

### 4.6 Logger Service (`src/backend/logger` — Owner: **Mario**)
- **Porta interna**: `8005` (HTTPS) | **Datastore**: `MongoDB` (`logger-mongo`, database `mesa_logs`, collection `events`).
- **Compiti**:
  1. Riceve eventi strutturati dai servizi interni e dal Gateway (`POST /logs`) validati tramite Pydantic.
  2. Sanitizza i payload assicurandosi di non salvare campi sensibili in chiaro (maschera eventuali `password`, `authorization`, `token` se presenti per errore).
  3. Persiste i documenti in MongoDB con indici su `timestamp`, `user_id`, `service`, `event_type`.
  4. Espone API di consultazione (`GET /logs`) con filtri query (`service`, `event_type`, `limit`), filtrando per `user_id == sub` quando chiamato tramite JWT utente.

#### Endpoint `logger`
1. `GET /health` $\rightarrow$ `200 OK`
2. `POST /logs` (Protetto `X-Internal-Service-Token`)
   - **Body**:
     ```json
     {
       "service": "login",
       "event_type": "LOGIN_SUCCESS",
       "level": "INFO",
       "user_id": "550e8400-e29b-41d4-a716-446655440000",
       "request_id": "req-uuid",
       "message": "User authenticated via OAuth2 password grant",
       "metadata": { "bf_hit": true }
     }
     ```
   - **201 Created**: `{"log_id": "mongo-object-id", "stored_at": "..."}`
   - **422 Unprocessable Entity** | **401/403** (`X-Internal-Service-Token` invalido).
3. `GET /logs` (Bearer JWT — oppure `X-Internal-Service-Token`)
   - Query: `?service=duels&event_type=DUEL_ENDED&limit=50` (max `limit=100`)
   - **200 OK**: `{"count": 10, "logs": [ ... ]}` (restituisce solo i log associati al `sub` del JWT).
   - **401 Unauthorized** | **422**.

---

## 5. Struttura Completa del Testing

### 5.1 Unit Tests (`tests/unit/<service>/`)
Framework: `pytest` (eseguito con `uv run pytest`).
- `registration`: hashing Argon2id+pepper, cifratura/decifratura Fernet email, inserimento e falsi positivi/negativi del Bloom Filter.
- `login`: generazione/verifica JWT `RS256`, gestione scadenza `exp`, revoca sessione `jti`.
- `cards_team`: caricamento `catalog.json` (20 carte), validazione team (5 carte, duplicati, ownership), magic bytes PNG/JPEG avatar.
- `duels`: transizioni FSM (`game_fsm.txt`), calcolo danno con fazione + carisma + 4 passive Lv.3, drop rate reward, gestione `WaitReplacement` e `ABANDON`.
- `logger`: sanitizzazione chiavi sensibili dai metadata, schema eventi.
- `gateway`: verifica token JWT, estrazione header, rate limiter.

### 5.2 Bruno Component Tests (`tests/bruno/components/<service>/`)
Per **tutti e 5 i servizi interni** (`registration`, `login`, `cards_team`, `duels`, `logger`), ogni cartella contiene una collection Bruno isolata che punta alla porta HTTPS del servizio (`https://localhost:8001`..`8005` esposte temporaneamente in profilo/override di test, o via container test) con **almeno 1 test `2xx` e 1 test `4xx` per ogni endpoint**:
- `registration`: `POST /register` (201, 409 duplicato, 422 username invalido), `GET /internal/bloom-filter` (200, 403 senza token interno), `POST /internal/verify-credentials` (200, 401 password errata).
- `login`: `POST /token` (200, 401 credenziali errate/BF miss), `GET /session` (200, 401 senza token), `POST /logout` (200, 401), `GET /.well-known/jwks.json` (200), `GET /internal/sessions/{jti}` (200, 403).
- `cards_team`: `GET /cards` (200, 422 level=99), `GET /cards/{id}` (200, 404), `GET /cards/{id}/image` (200, 404), `POST /player/initialize` (201, 409, 422), `GET /player/profile` (200, 401), `PUT /player/avatar` (200, 415/400), `GET /player/avatar` (200, 404), `GET /collection` (200, 401), `PUT /team` (200, 422 size != 5, 403 carta non posseduta), `PATCH /team/swap` (200, 422), `POST /team/validate` (200 valid & invalid).
- `duels`: `GET /encounters` (200, 401), `POST /duels` (201, 422 team/slot invalidi, 409 duello attivo), `GET /duels/active` (200, 404), `POST /duels/{id}/action` (200 ATTACK/SWAP/ABANDON, 422 azione invalida), `GET /duels/{id}` (200, 404), `GET /duels/history` (200, 401), `GET /duels/history/{id}` (200, 404).
- `logger`: `POST /logs` (201, 422 schema invalido, 403 senza internal token), `GET /logs` (200, 401 senza JWT, 422 limit > 100).

*(Nota per test isolati di `login` e `duels`: si possono avviare i rispettivi container con uno stub HTTP leggero o con mock/fixture documentato nel README e nel report, oppure durante i component tests con `registration`/`cards_team` mockati via stub `tests/unit` / mock server per garantire isolamento al 100%.)*

### 5.3 Bruno Integration Tests (`tests/bruno/integration/`)
Eseguiti contro l'intera architettura avviata con `docker compose up`, puntando **solo** a `https://localhost:8443` (Gateway):
1. Registrazione nuovo giocatore (`US-01`) $\rightarrow$ `201`
2. Login OAuth2 (`US-02`) $\rightarrow$ `200`, salva `access_token` nell'environment Bruno
3. Tentativo accesso a `/collection` con token invalido/scaduto (`US-05`) $\rightarrow$ `401`
4. Sfoglia catalogo + dettagli + immagine (`US-10`, `US-11`) $\rightarrow$ `200`
5. Inizializzazione fazione `DX` e ricezione 5 starter (`US-06`, `US-08`) $\rightarrow$ `201`
6. Upload avatar PNG valido e tentativo file falso `.txt` rinominato `.png` (`US-04`) $\rightarrow$ `200` e `400/415`
7. Validazione team incompleto (`US-16`) $\rightarrow$ `valid: false` / `422`, poi salvataggio team valido da 5 carte (`US-14`) $\rightarrow$ `200`
8. Lista encounters (`US-17`), avvio duello (`US-18`), esecuzione turni fino a fine partita (`US-19`, `US-22`), verifica risultato (`US-20`), verifica collezione aggiornata con eventuale reward (`US-12`) e storico encounter persistito (`US-23`, `US-24`)
9. Secondo duello + verifica `GET /api/v1/duels/active` (`US-25`) + fuga `ABANDON` (`US-21`)
10. Logout (`POST /api/v1/auth/logout`) + riutilizzo dello stesso JWT (`US-05`) $\rightarrow$ `401`

### 5.4 Performance Testing (`tests/locust/locustfile.py`)
Colpisce esclusivamente `https://localhost:8443` con scenari pesati realistici:
- Setup utente: registrazione + login + initialize + create team.
- Task frequenti: `GET /api/v1/cards`, `GET /api/v1/collection`, `GET /api/v1/encounters`, `GET /api/v1/player/profile`, ciclo breve `POST /api/v1/duels` -> `ATTACK` -> `ABANDON` -> `GET /api/v1/duels/history`.

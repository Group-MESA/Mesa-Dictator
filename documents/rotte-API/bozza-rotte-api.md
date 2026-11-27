# Bozza delle Rotte REST API — Progetto Mesa-Dictator (Monster Tamers)

Questa bozza definisce tutte le rotte REST API suddivise in modo granulare sugli **8 microservizi distinti** attualmente previsti dal progetto, basandosi su `functional-requirements.pdf`, `project-backlog.pdf`, `acceptance-criteria.pdf` e gli schemi in `architetture/`.

> [!IMPORTANT]
> **Principi di questa bozza:**
> 1. **8 Microservizi Distinti:** `API Gateway`, `Registration Service`, `Auth Service`, `Collection & Catalogue Service`, `Team Service`, `Encounter Service`, `History Service`, `DB Manager Service`.
> 2. **Massima granularità delle rotte:** Ogni operazione (es. `attack`, `swap`, `escape`, sostituzione carta, rimozione carta, validazione) ha una propria rotta dedicata, così da poterle eventualmente accorpare in seguito.
> 3. **Fazioni (`Right` / `Left` - US-08 & US-06):** Le fazioni indicano l'orientamento delle carte (e quindi quale dei due starter pack da 5 carte viene assegnato all'inizio). Sono documentate **entrambe le varianti di rotta** (in fase di registrazione oppure al primo login).

---

## 1. Architettura a 8 Microservizi

```mermaid
flowchart LR
    FE["Frontend (Web UI)"] -- "HTTPS REST (OAuth2 JWT)" --> GW["1. API Gateway"]

    subgraph Docker Compose Network
        GW --> REG["2. Registration Service"]
        GW --> AUTH["3. Auth Service (Login/Session/Profile)"]
        GW --> COLL["4. Collection & Catalogue Service"]
        GW --> TEAM["5. Team Service"]
        GW --> ENC["6. Encounter Service"]
        GW --> HIST["7. History Service"]

        REG -. "HTTPS" .-> DBM["8. DB Manager Service\n(+ Redis / Bloom Filter / DB)"]
        AUTH -. "HTTPS" .-> DBM
        COLL -. "HTTPS" .-> DBM
        TEAM -. "HTTPS" .-> DBM
        ENC -. "HTTPS" .-> DBM
        HIST -. "HTTPS" .-> DBM

        ENC -. "Internal HTTPS:\nSave encounter history" .-> HIST
        ENC -. "Internal HTTPS:\nGrant reward card" .-> COLL
        ENC -. "Internal HTTPS:\nValidate deployed team" .-> TEAM
        TEAM -. "Internal HTTPS:\nVerify card ownership" .-> COLL
    end
```

---

## 2. Rotte Esterne (Client $\rightarrow$ `1. API Gateway` $\rightarrow$ Microservizi)

Tutte le chiamate dal Frontend passano per l'**API Gateway**, che espone le rotte sotto `/api/...` e le inoltra al microservizio competente dopo aver validato il token JWT (tramite `Auth Service`).

---

### Microservizio 2: `Registration Service`
Gestisce la creazione dell'account (**US-01**), l'inserimento nel Bloom Filter / Cache (`architetture/bozza-2-Architettura-auth.png`) e l'eventuale assegnazione iniziale delle carte (**US-06**, **US-08**).

| Metodo | Rotta API Gateway | Rotta Interna Microservizio | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `POST` | `/api/auth/register` | `POST /register` | Pubblica | **US-01** | **Registrazione standard (senza scelta immediata del mazzo).**<br>• **Body:** `{ "username": "...", "password": "..." }`<br>• **Logica:** Verifica che l'username non esista, fa l'hashing della password e salva l'utente tramite `DB Manager`.<br>• **Response `201`:** `{ "user_id": "...", "username": "...", "starter_assigned": false }` (`400` dati non validi, `409` username già in uso). |
| `POST` | `/api/auth/register-with-starter` *(Opzione A per US-08)* | `POST /register-with-starter` | Pubblica | **US-01**, **US-06**, **US-08** | **Registrazione con scelta contestuale del mazzo iniziale (`Right` o `Left`).**<br>• **Body:** `{ "username": "...", "password": "...", "starter_pack": "Right" \| "Left" }`<br>• **Logica:** Crea l'account e invoca internamente `Collection & Catalogue Service` per assegnare subito le 5 carte iniziali della fazione scelta (`Right` o `Left`).<br>• **Response `201`:** `{ "user_id": "...", "username": "...", "starter_pack": "Right", "initial_cards_count": 5 }`. |
| `GET` | `/api/auth/register/check-username` | `GET /check-username?username=...` | Pubblica | **US-01** | **Controllo disponibilità username (via Bloom Filter / Redis).**<br>• **Response `200`:** `{ "available": true \| false }`. |

---

### Microservizio 3: `Auth Service` (Login, Sessione & Profilo Giocatore)
Gestisce il login OAuth2/JWT (**US-02**), il recupero della sessione salvata (**US-03**), la protezione delle rotte e scadenza sessione (**US-05**) e l'immagine/nome profilo (**US-04**).

| Metodo | Rotta API Gateway | Rotta Interna Microservizio | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `POST` | `/api/auth/login` | `POST /login` | Pubblica | **US-02**, **US-03**, **US-05** | **Login giocatore (OAuth2 Password Flow).**<br>• **Body:** `{ "username": "...", "password": "..." }`<br>• **Logica:** Verifica in Cache Redis / Bloom Filter / `DB Manager` (`architetture/bozza-2-Architettura-auth.png`), emette il JWT e restituisce lo stato della sessione salvata (**US-03**).<br>• **Response `200`:** `{ "access_token": "<JWT>", "token_type": "Bearer", "expires_in": 3600, "is_first_login": true \| false, "has_active_encounter": true \| false }` (`401` credenziali errate). |
| `POST` | `/api/auth/logout` | `POST /logout` | 🔒 JWT | **US-05** | **Logout e revoca del token JWT in Redis.**<br>• **Response `200`:** `{ "message": "Session terminated" }`. |
| `POST` | `/api/auth/refresh` | `POST /refresh` | 🔒 JWT | **US-05** | **Rinnovo del token JWT prima della scadenza** (se scaduto restituisce `401` come richiesto da **US-05**: *"WHEN the player tries any action THEN the player must log in again"*). |
| `GET` | `/api/auth/session` | `GET /session` | 🔒 JWT | **US-03**, **US-05**, **US-25** | **Verifica sessione e recupero stato di gioco salvato.**<br>• **Response `200`:** `{ "user_id": "...", "username": "...", "starter_claimed": true \| false, "active_encounter_id": "..." \| null }`. |
| `GET` | `/api/auth/profile` | `GET /profile` | 🔒 JWT | **US-03**, **US-04** | **Visualizza i dati del profilo del giocatore (nome, avatar).**<br>• **Response `200`:** `{ "user_id": "...", "username": "...", "display_name": "...", "avatar_url": "..." }`. |
| `PATCH` | `/api/auth/profile/name` | `PATCH /profile/name` | 🔒 JWT | **US-04** | **Aggiorna il nome visualizzato del giocatore.**<br>• **Body:** `{ "display_name": "..." }`<br>• **Response `200`:** `{ "display_name": "..." }`. |
| `PUT` | `/api/auth/profile/avatar` | `PUT /profile/avatar` | 🔒 JWT | **US-04** | **Carica o aggiorna l'immagine profilo del giocatore.**<br>• **Body:** `multipart/form-data` (file immagine).<br>• **Validazione (da AC US-04):** Controlla formato consentito (`png`, `jpg`, `webp`) e dimensione massima.<br>• **Response `200`:** `{ "avatar_url": "..." }` (`400`/`413`/`415` se formato o dimensione non validi). |
| `GET` | `/api/auth/profile/avatar` | `GET /profile/avatar` | 🔒 JWT | **US-04** | **Recupera l'immagine profilo del giocatore loggato.** |

---

### Microservizio 4: `Collection & Catalogue Service`
Gestisce il catalogo generale di tutte le carte (**US-10**, **US-11**), la collezione personale posseduta (**US-09**), l'assegnazione delle 5 carte iniziali (**US-06**) e la scelta tra il mazzo iniziale `Right` o `Left` (**US-08**), oltre all'aggiunta delle carte vinte (**US-12**).

| Metodo | Rotta API Gateway | Rotta Interna Microservizio | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `GET` | `/api/catalogue/cards` | `GET /catalogue/cards` | 🔒 JWT *(o Pubblica)* | **US-10** | **Sfoglia tutte le carte presenti nel catalogo del gioco.**<br>• **Query opzionali:** `?faction=Right\|Left&rarity=...`<br>• **Response `200`:** `[ { "card_id": "...", "name": "...", "faction": "Right" \| "Left", "rarity": "...", "image_url": "..." } ]`. |
| `GET` | `/api/catalogue/cards/{card_id}` | `GET /catalogue/cards/{card_id}` | 🔒 JWT *(o Pubblica)* | **US-11** | **Visualizza tutti i campi e le statistiche di una singola carta del catalogo.**<br>• **Response `200`:** `{ "card_id": "...", "name": "...", "faction": "Right" \| "Left", "hp": 120, "attack": 30, "defense": 15, "ability": "...", "rarity": "...", "description": "...", "image_url": "..." }` (`404` se non esiste). |
| `GET` | `/api/catalogue/cards/{card_id}/image` | `GET /catalogue/cards/{card_id}/image` | Pubblica / JWT | **US-11** | **Restituisce il file immagine della carta** (oppure redirect all'asset). |
| `GET` | `/api/catalogue/starter-packs` | `GET /catalogue/starter-packs` | 🔒 JWT | **US-06**, **US-08** | **Visualizza l'anteprima dei due team/pacchetti iniziali (`Right` e `Left`).**<br>• Permette al giocatore appena registrato di vedere le due opzioni `Right` e `Left` prima di scegliere (**US-08**).<br>• **Response `200`:** `{ "Right": [ ...5 cards... ], "Left": [ ...5 cards... ] }`. |
| `POST` | `/api/collection/starter-pack` *(Opzione B per US-08 & US-06)* | `POST /collection/starter-pack` | 🔒 JWT | **US-06**, **US-08** | **Scelta del team/pacchetto iniziale (`Right` o `Left`) al primo login.**<br>• **Comportamento (da AC US-06 e US-08):** *"GIVEN a newly registered account, WHEN I first login, THEN I can choose between two teams which are Right or Left"* e *"THEN I have 5 cards selected for me"*.<br>• **Body:** `{ "faction": "Right" \| "Left" }` (se non specificato, o se US-08 viene disattivata, assegna 5 carte di default).<br>• **Response `201`:** `{ "message": "Starter cards assigned", "faction_chosen": "Right", "cards": [ ...5 cards... ] }` (`409 Conflict` se il giocatore ha già riscattato le 5 carte iniziali). |
| `POST` | `/api/collection/starter-random` *(Alternativa solo US-06)* | `POST /collection/starter-random` | 🔒 JWT | **US-06** | **Assegnazione automatica di 5 carte iniziali al primo login senza scelta fazione** (utile se si vuole testare **US-06** indipendentemente da **US-08**). |
| `GET` | `/api/collection/cards` | `GET /collection/cards` | 🔒 JWT | **US-09** | **Visualizza tutte e sole le carte possedute dal giocatore.**<br>• **Comportamento (da AC US-09):** Restituisce esclusivamente le carte presenti nella collezione personale del giocatore.<br>• **Response `200`:** `{ "total_owned": 5, "cards": [ ... ] }`. |
| `GET` | `/api/collection/cards/{card_id}` | `GET /collection/cards/{card_id}` | 🔒 JWT | **US-09**, **US-11** | **Visualizza i dettagli di una specifica carta posseduta dal giocatore.**<br>• **Response `200`:** Dettagli completi della carta (`404` se il giocatore non possiede quella carta). |

---

### Microservizio 5: `Team Service`
Gestisce la creazione, modifica e validazione del team di **5 carte possedute** (**US-14, US-15, US-16**). Ogni operazione ha una rotta distinta.

| Metodo | Rotta API Gateway | Rotta Interna Microservizio | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `GET` | `/api/team` | `GET /team` | 🔒 JWT | **US-03**, **US-14** | **Recupera il team attualmente configurato dal giocatore.**<br>• **Response `200`:** `{ "user_id": "...", "cards": [ ... ], "count": 5, "is_valid": true }`. |
| `POST` | `/api/team` | `POST /team` | 🔒 JWT | **US-14** | **Crea un nuovo team con 5 carte possedute.**<br>• **Comportamento (da AC US-14):** *"GIVEN a player who owns at least 5 cards, WHEN the player creates a team with 5 owned cards, THEN the team is used for the encounter"*.<br>• **Body:** `{ "card_ids": ["c1", "c2", "c3", "c4", "c5"] }`<br>• **Response `201`:** Team creato (`400` se non sono 5 carte o se il giocatore non le possiede). |
| `PUT` | `/api/team/cards/replace` | `PUT /team/cards/replace` | 🔒 JWT | **US-15** | **Sostituisce una carta esistente nel team con un'altra carta posseduta.**<br>• **Comportamento (da AC US-15):** *"GIVEN an existing team, WHEN the player replaces a card with another owned card, THEN the team is updated"*.<br>• **Body:** `{ "old_card_id": "c2", "new_card_id": "c8" }`<br>• **Response `200`:** Team aggiornato (`400` se `new_card_id` non è posseduta o è già nel team, `404` se `old_card_id` non è nel team). |
| `POST` | `/api/team/cards/add` | `POST /team/cards/add` | 🔒 JWT | **US-14**, **US-15** | **Aggiunge una singola carta posseduta al team** (utile durante la composizione passo-passo del team).<br>• **Body:** `{ "card_id": "c8" }`<br>• **Response `200`:** Team aggiornato. |
| `DELETE` | `/api/team/cards/{card_id}` | `DELETE /team/cards/{card_id}` | 🔒 JWT | **US-15** | **Rimuove una singola carta dal team.**<br>• **Response `200`:** Team aggiornato (ora con $< 5$ carte, quindi temporaneamente non valido finché non viene completato). |
| `GET` | `/api/team/validate` | `GET /team/validate` | 🔒 JWT | **US-16** | **Controlla la validità del team attuale rispetto alle regole di gioco.**<br>• **Comportamento (da AC US-16):** *"GIVEN a team with fewer or more than 5 cards, WHEN its validity is checked, THEN the team is not valid and the reason states the required number of cards"*.<br>• **Response `200` (Valido):** `{ "is_valid": true, "card_count": 5, "required_cards": 5, "reason": null }`<br>• **Response `200` / `422` (Non valido):** `{ "is_valid": false, "card_count": 4, "required_cards": 5, "reason": "The team is not valid: exactly 5 owned cards are required." }`. |

---

### Microservizio 6: `Encounter Service`
Gestisce gli scontri a turni (**US-17, US-18, US-19, US-20, US-21, US-22, US-25**). Tutte le azioni del giocatore sono separate in rotte distinte.

| Metodo | Rotta API Gateway | Rotta Interna Microservizio | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `GET` | `/api/encounters/available` | `GET /encounters/available` | 🔒 JWT | **US-17** | **Visualizza gli scontri disponibili e le loro caratteristiche.**<br>• **Comportamento (da AC US-17):** Per ogni scontro mostra: team avversario (5 carte), difficoltà, possibile ricompensa e probabilità di fuga.<br>• **Response `200`:** `[ { "encounter_template_id": "enc_1", "difficulty": "Easy"\|"Medium"\|"Hard", "opponent_team": [ ...5 cards... ], "possible_reward": { "description": "...", "rarity_chances": { ... } }, "escape_probability": 0.5 } ]`. |
| `GET` | `/api/encounters/available/{template_id}` | `GET /encounters/available/{template_id}` | 🔒 JWT | **US-17** | **Dettaglio di un singolo scontro disponibile prima di iniziarlo.** |
| `POST` | `/api/encounters/start` | `POST /encounters/start` | 🔒 JWT | **US-18** | **Inizia uno scontro schierando 3 carte in campo e 2 in riserva.**<br>• **Comportamento (da AC US-18):** *"GIVEN a valid team of the player and an available encounter, WHEN the player starts the encounter choosing 3 cards of the team to deploy, THEN the battle starts with those 3 cards on the field and the other 2 in reserve"*.<br>• **Body:** `{ "encounter_template_id": "enc_1", "field_card_ids": ["c1", "c2", "c3"] }` (le altre 2 carte del team di 5 vanno automaticamente in `reserve_cards`).<br>• **Response `201`:** Stato iniziale dello scontro (`encounter_id`, `status`: `"in_progress"`, `turn`: `"player"`, `player_field`: 3 carte, `player_reserve`: 2 carte, `opponent_cards`: 5 carte con i rispettivi HP). |
| `GET` | `/api/encounters/active` | `GET /encounters/active` | 🔒 JWT | **US-03**, **US-25** | **Recupera lo scontro attivo in corso (ripristino post-disconnessione).**<br>• **Comportamento (da AC US-25):** *"WHEN he lose the connection or there are any type of interruption with the server THEN the server allows to restart from where he stopped"*.<br>• **Response `200`:** Stato completo dello scontro in corso (`404` se non c'è alcuno scontro attivo). |
| `GET` | `/api/encounters/{encounter_id}/state` | `GET /encounters/{encounter_id}/state` | 🔒 JWT | **US-18**, **US-25** | **Stato aggiornato di uno specifico scontro** (HP carte in campo, HP carte in riserva, HP delle 5 carte avversarie, turno corrente). |
| `POST` | `/api/encounters/{encounter_id}/attack` | `POST /encounters/{encounter_id}/attack` | 🔒 JWT | **US-19**, **US-22**, **US-12** | **Azione di Attacco durante il turno del giocatore.**<br>• **Body:** `{ "attacker_card_id": "c1", "target_opponent_card_id": "opp_2" }`<br>• **Logica (AC US-22, US-19, US-12):**<br>  1. Applica il danno alla carta avversaria.<br>  2. Se tutte e 5 le carte avversarie raggiungono `0 HP`, lo scontro termina immediatamente con `outcome: "win"` (**US-19**), richiede internamente a `Collection Service` l'assegnazione di una carta casuale (più rara più è alta la difficoltà, **US-12**) e salva lo scontro su `History Service`.<br>  3. Se lo scontro non è finito, il turno passa all'avversario (che esegue la sua mossa) e ritorna lo stato aggiornato.<br>• **Response `200`:** Stato aggiornato, log del turno ed eventuale esito finale. |
| `POST` | `/api/encounters/{encounter_id}/swap` | `POST /encounters/{encounter_id}/swap` | 🔒 JWT | **US-22** | **Azione di Scambio (`swap`) tra una carta in campo e una in riserva.**<br>• **Body:** `{ "field_card_id": "c1", "reserve_card_id": "c4" }`<br>• **Logica (AC US-22):** Scambia la carta in campo con quella in riserva, consuma il turno del giocatore e fa eseguire il turno all'avversario.<br>• **Response `200`:** Stato aggiornato dello scontro. |
| `POST` | `/api/encounters/{encounter_id}/escape` | `POST /encounters/{encounter_id}/escape` | 🔒 JWT | **US-21**, **US-22** | **Azione di Fuga (`escape`) dallo scontro.**<br>• **Comportamento (da AC US-21 & US-22):** Tenta o esegue l'uscita dallo scontro in base alle regole/probabilità di fuga dello scontro.<br>• Se la fuga riesce: chiude lo scontro con `outcome: "escaped"`, lo registra nello storico (`History Service`) e permette al giocatore di uscire.<br>• Se la fuga è probabilistica e fallisce: il turno passa all'avversario.<br>• **Response `200`:** `{ "escaped": true \| false, "status": "completed" \| "in_progress", ... }`. |
| `GET` | `/api/encounters/{encounter_id}/result` | `GET /encounters/{encounter_id}/result` | 🔒 JWT | **US-20** | **Visualizza l'esito finale di uno scontro appena terminato.**<br>• **Comportamento (da AC US-20):** *"GIVEN an encounter that has ended, WHEN the player views its result, THEN the player sees the outcome, the team used"* (e l'eventuale carta vinta per **US-12**).<br>• **Response `200`:** `{ "encounter_id": "...", "outcome": "win" \| "loss" \| "escaped", "team_used": [ ...5 cards... ], "reward_card": { ... } \| null }` (`400` se lo scontro è ancora in corso). |

---

### Microservizio 7: `History Service`
Gestisce l'archivio immutabile degli scontri completati e le relative statistiche (**US-23, US-24, US-25**).

| Metodo | Rotta API Gateway | Rotta Interna Microservizio | Auth | User Story | Descrizione, Payload & Risposta |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `GET` | `/api/history/encounters` | `GET /history/encounters` | 🔒 JWT | **US-23** | **Lista di tutti gli scontri completati dal giocatore.**<br>• **Comportamento (da AC US-23):** *"GIVEN a player who has completed at least one encounter, WHEN the player opens the history, THEN all encounters are listed each one with date and outcome"*.<br>• **Response `200`:** `[ { "encounter_id": "...", "date": "2026-11-12T12:00:00Z", "outcome": "win" \| "loss" \| "escaped", "difficulty": "Hard" } ]`. |
| `GET` | `/api/history/encounters/{encounter_id}` | `GET /history/encounters/{encounter_id}` | 🔒 JWT | **US-24** | **Dettagli e statistiche di un singolo scontro passato.**<br>• **Comportamento (da AC US-24):** *"GIVEN an encounter in the history, WHEN the player opens its details, THEN the player sees the encounter statistics"*.<br>• **Response `200`:** `{ "encounter_id": "...", "date": "...", "outcome": "win", "difficulty": "Hard", "team_used": [ ... ], "opponent_team": [ ... ], "statistics": { "turns_played": 7, "total_damage_dealt": 450, "total_damage_taken": 180, "cards_knocked_out": 5, "player_cards_lost": 1 }, "reward_card": { ... } }`. |

---

## 3. Rotte Interne (Backend-to-Backend, NON esposte sull'API Gateway)

Queste rotte sono accessibili **solo all'interno della rete Docker Compose** in HTTPS tra i microservizi.

### A. Comunicazione di Dominio tra Microservizi Interni

| Metodo | Microservizio Destinatario | Rotta Interna | Chiamato da | User Story | Descrizione |
| :--- | :--- | :--- | :--- | :---: | :--- |
| `GET` | `3. Auth Service` | `/internal/auth/verify-token` | `1. API Gateway` | **US-05** | Verifica firma, scadenza e validità in Redis del token JWT prima di inoltrare la richiesta. |
| `POST` | `4. Collection & Catalogue` | `/internal/collections/{user_id}/starter` | `2. Registration Service` | **US-06**, **US-08** | Assegna le 5 carte iniziali (del mazzo `Right`, `Left` o default) all'utente `{user_id}` appena registrato. |
| `POST` | `4. Collection & Catalogue` | `/internal/collections/{user_id}/reward` | `6. Encounter Service` | **US-12**, **US-25** | Estrae una carta premio con probabilità di rarità pesata sulla `difficulty` dello scontro vinto e la aggiunge alla collezione di `{user_id}`. Restituisce la carta estratta all'`Encounter Service`. |
| `POST` | `4. Collection & Catalogue` | `/internal/collections/{user_id}/verify-ownership` | `5. Team Service` | **US-14**, **US-15**, **US-25** | Riceve una lista di `card_ids` e verifica che il giocatore `{user_id}` le possieda tutte. |
| `GET` | `5. Team Service` | `/internal/teams/{user_id}/validate-for-battle` | `6. Encounter Service` | **US-16**, **US-18** | Verifica che il team del giocatore `{user_id}` sia valido (esattamente 5 carte possedute) e restituisce i dati completi delle 5 carte per avviare lo scontro. |
| `POST` | `7. History Service` | `/internal/history/encounters` | `6. Encounter Service` | **US-23**, **US-24**, **US-25** | Registra in modo permanente uno scontro appena terminato (`win`, `loss` o `escaped`) con data, esito, team usato, ricompensa e statistiche complete. |

---

### B. Microservizio 8: `DB Manager Service` (Rotte Interne di Persistenza)
Poiché il `DB Manager` è trattato come microservizio a sé stante che incapsula l'accesso al database (e alla cifratura dei dati sensibili richiesta nella sezione *6. Security* di `functional-requirements.pdf`), espone rotte CRUD interne per gli altri microservizi:

| Area Dati | Metodo e Rotta Interna sul `DB Manager` | Chiamato da | Scopo |
| :--- | :--- | :--- | :--- |
| **Users & Auth** | `POST /db/users`<br>`GET /db/users/by-username/{username}`<br>`GET /db/users/{user_id}`<br>`PATCH /db/users/{user_id}/profile`<br>`PUT /db/users/{user_id}/avatar` | `Registration Service`,<br>`Auth Service` | Salvataggio credenziali cifrate/hashate, lettura utente per login, aggiornamento profilo e avatar. |
| **Catalogue & Collections** | `GET /db/catalogue/cards`<br>`GET /db/catalogue/cards/{card_id}`<br>`GET /db/collections/{user_id}`<br>`POST /db/collections/{user_id}/cards` | `Collection & Catalogue Service` | Lettura catalogo carte, lettura carte possedute da un utente, inserimento delle 5 carte iniziali o delle carte vinte. |
| **Teams** | `GET /db/teams/{user_id}`<br>`PUT /db/teams/{user_id}`<br>`PATCH /db/teams/{user_id}/cards`<br>`DELETE /db/teams/{user_id}/cards/{card_id}` | `Team Service` | Lettura e salvataggio del team di 5 carte del giocatore. |
| **Encounters (Active & Templates)** | `GET /db/encounter-templates`<br>`GET /db/encounter-templates/{template_id}`<br>`POST /db/active-encounters`<br>`GET /db/active-encounters/by-user/{user_id}`<br>`GET /db/active-encounters/{encounter_id}`<br>`PUT /db/active-encounters/{encounter_id}/state`<br>`DELETE /db/active-encounters/{encounter_id}` | `Encounter Service` | Lettura sfide disponibili e persistenza turno-per-turno dello scontro attivo (garantisce **US-25** in caso di crash o disconnessione). |
| **History** | `POST /db/history/encounters`<br>`GET /db/history/encounters/by-user/{user_id}`<br>`GET /db/history/encounters/{encounter_id}` | `History Service` | Archiviazione permanente e lettura dello storico scontri e statistiche. |

---

### C. Healthcheck (Tutti gli 8 Microservizi)

| Metodo | Rotta | Descrizione |
| :--- | :--- | :--- |
| `GET` | `/health` | Restituisce `200 OK` `{ "status": "healthy", "service": "<service_name>" }` per Docker Compose e monitoraggio. |

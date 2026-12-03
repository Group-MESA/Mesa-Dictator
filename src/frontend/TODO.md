# TODO — Frontend Standalone (`src/frontend`)

**Owner**: Enrico Fiasco (+ supporto team)  
**Stack**: SvelteKit 5 + TypeScript + Vite (già inizializzato in [package.json](./package.json))  
**Porta**: `4173` (container Docker **separato**, **fuori** dalla rete Docker Compose backend)  
**Riferimenti**: [GUIDELINE.md](../../GUIDELINE.md) · [docs/api-contracts.md](../../docs/api-contracts.md) · [docs/openapi/gateway.yaml](../../docs/openapi/gateway.yaml)

---

## 1. Vincoli Architetturali Obbligatori
- [ ] **Isolamento Container**: il frontend ha il proprio `Dockerfile` (`node:22.11.0-alpine`, utente non-root `node` / `appuser`, build statica/Node adapter) e **NON** va inserito in `compose.yaml`.
- [ ] **Unico Target API**: tutte le chiamate fetch vanno effettuate **esclusivamente** dal browser verso `https://localhost:8443/api/v1/...` (API Gateway).
- [ ] **Zero Business Logic**: il client **non calcola mai** danni, bonus fazione, drop rate o validità del team; si limita a mostrare i dati e i pacchetti JSON ricevuti dal backend.

## 2. Client API & Gestione Sessione (`src/lib/api/`)
- [ ] Configurare `PUBLIC_API_BASE_URL=https://localhost:8443/api/v1` (documentando nel `README.md` l'eventuale accettazione del certificato TLS self-signed di `localhost:8443` nel browser).
- [ ] Creare wrapper `apiFetch` che allega `Authorization: Bearer <token>` (salvato in `sessionStorage` / store Svelte) e intercetta automaticamente `401 Unauthorized`: pulisce la sessione e reindirizza a `/login` (**US-05**).
- [ ] Tipizzare in TypeScript tutti i payload chiave (`PlayerProfile`, `Card`, `OwnedCard`, `EncounterStage`, `DuelStateSnapshot`, `CardBattleState`, `ErrorResponse`).

## 3. Pagine & Flussi UI (`src/routes/`)
- [ ] `/login` & `/register` (**US-01, US-02**):
  - Form registrazione (`username`, `password`, `email` opzionale) $\rightarrow$ `POST /auth/register`.
  - Form login (`username`, `password`) $\rightarrow$ `POST /auth/token` (invio `application/x-www-form-urlencoded`).
- [ ] `/onboarding` (**US-06, US-08**):
  - Se `profile.initialized === false`, mostra scelta fazione `DX` (+5% ATK se tavolo omogeneo DX) vs `SX` (+5% DEF se tavolo omogeneo SX) $\rightarrow$ `POST /player/initialize`, mostrando le 5 carte starter Lv.1 ricevute.
- [ ] `/profile` (**US-03, US-04**):
  - Visualizza username, fazione, avatar (`GET /player/avatar`), contatori encounters (`wins`, `losses`, `escapes`, `total`) e upload nuovo avatar PNG/JPEG max 2 MiB (`PUT /player/avatar`).
- [ ] `/cards` & `/collection` (**US-09, US-10, US-11**):
  - Catalogo completo 20 carte (`GET /cards`, filtro livello/fazione) + modale dettaglio con immagine `GET /cards/{card_id}/image`, stats e passiva Lv.3.
  - Collezione personale (`GET /collection`).
- [ ] `/team` (**US-14, US-15, US-16**):
  - Selezione di 5 carte possedute, verifica live tramite `POST /team/validate` (mostrando motivo se invalido), salvataggio via `PUT /team` e swap rapido via `PATCH /team/swap`.
- [ ] `/encounters` (**US-17, US-18, US-25**):
  - Verifica all'apertura se esiste un duello sospeso (`GET /duels/active`); se presente, offre pulsante **"Riprendi Duello"** (o redirect automatico a `/duel/[id]`).
  - Mostra la mappa lineare degli **8 Stage** (`stage_1`..`stage_8` Boss): distingue stage sbloccati/ripetibili da quelli bloccati, con squadra nemica, drop rate reward e `escape_probability: 1.0`.
  - Modale pre-battaglia per scegliere 3 carte in campo e 2 in riserva dal team valido $\rightarrow$ `POST /duels`.
- [ ] `/duel/[id]` (**US-19, US-20, US-21, US-22, US-25**):
  - Renderizza l'arena esclusivamente dal pacchetto JSON **`DuelStateSnapshot`** (`player_active`, `player_reserve`, `enemy_active`, `enemy_reserve`, barre HP `hp/max_hp`, badge `player_faction_bonus_active`, log combattimento).
  - Adatta i controlli visibili al campo `fsm_state`:
    - `PlayerTurn`: selezione attaccante/bersaglio (`ATTACK`), scambio campo/panchina (`SWAP_CARD`), tasto `ESCAPE` (fuga assicurata al 100%).
    - `WaitReplacement`: evidenzia gli slot KO del player e consente solo `CHOOSE_CARD` dalla riserva viva (o `ESCAPE`).
    - `GameOver`: mostra risultato (`win` / `loss` / `escaped`), eventuale carta reward ottenuta (`reward_card`) e sblocco stage successivo (`unlocked_stage`).
- [ ] `/history` & `/history/[id]` (**US-23, US-24**):
  - Lista incontri conclusi e pagina dettaglio statistiche.

## 4. Verifica & Testing
- [ ] Eseguire `cd src/frontend && npm run check && npm run build`.
- [ ] Verificare l'avvio isolato del container standalone senza rete Compose backend e il flusso completo di gioco contro `https://localhost:8443`.

# TODO — Standalone Frontend (`src/frontend`)

**Owner**: Enrico Fiasco (+ team support)  
**Stack**: SvelteKit 5 + TypeScript + Vite (already initialized in [package.json](./package.json))  
**Port**: `4173` (**separate** Docker container, **outside** the backend Docker Compose network)  
**References**: [GUIDELINE.md](../../GUIDELINE.md) · [docs/api-contracts.md](../../docs/api-contracts.md) · [docs/openapi/gateway.yaml](../../docs/openapi/gateway.yaml)

---

## 1. Mandatory Architectural Constraints
- [ ] **Container Isolation**: the frontend has its own `Dockerfile` (`node:22.11.0-alpine`, non-root user `node` / `appuser`, static/Node adapter build) and **must NOT** be added to `compose.yaml`.
- [ ] **Single API Target**: all fetch calls must be made **exclusively** from the browser to `https://localhost:8443/api/v1/...` (API Gateway).
- [ ] **Zero Business Logic**: the client **never computes** damage, faction bonuses, drop rates, or team validity; it only renders data and JSON payloads received from the backend.

## 2. API Client & Session Management (`src/lib/api/`)
- [ ] Configure `PUBLIC_API_BASE_URL=https://localhost:8443/api/v1` (documenting in `README.md` how to accept the self-signed TLS certificate for `localhost:8443` in the browser if needed).
- [ ] Create an `apiFetch` wrapper that attaches `Authorization: Bearer <token>` (stored in `sessionStorage` / Svelte store) and automatically intercepts `401 Unauthorized`: clears the session and redirects to `/login` (**US-05**).
- [ ] Define TypeScript types for all key payloads (`PlayerProfile`, `Card`, `OwnedCard`, `EncounterStage`, `DuelStateSnapshot`, `CardBattleState`, `ErrorResponse`).

## 3. Pages & UI Flows (`src/routes/`)
- [ ] `/login` & `/register` (**US-01, US-02**):
  - Registration form (`username`, `password`, optional `email`) $\rightarrow$ `POST /auth/register`.
  - Login form (`username`, `password`) $\rightarrow$ `POST /auth/token` (send as `application/x-www-form-urlencoded`).
- [ ] `/onboarding` (**US-06, US-08**):
  - If `profile.initialized === false`, show faction choice `DX` (+5% ATK if homogeneous DX board) vs `SX` (+5% DEF if homogeneous SX board) $\rightarrow$ `POST /player/initialize`, displaying the 5 received Lv.1 starter cards.
- [ ] `/profile` (**US-03, US-04**):
  - Display username, faction, avatar (`GET /player/avatar`), encounter counters (`wins`, `losses`, `escapes`, `total`), and upload a new PNG/JPEG avatar up to 2 MiB (`PUT /player/avatar`).
- [ ] `/cards` & `/collection` (**US-09, US-10, US-11**):
  - Full 20-card catalog (`GET /cards`, filter by level/faction) + detail modal with `GET /cards/{card_id}/image`, stats, and Lv.3 passive.
  - Personal collection (`GET /collection`).
- [ ] `/team` (**US-14, US-15, US-16**):
  - Select 5 owned cards, live validation via `POST /team/validate` (showing the reason if invalid), save via `PUT /team`, and quick swap via `PATCH /team/swap`.
- [ ] `/encounters` (**US-17, US-18, US-25**):
  - Check on load whether an active duel exists (`GET /duels/active`); if present, offer a **"Resume Duel"** button (or automatic redirect to `/duel/[id]`).
  - Display the linear map of the **8 Stages** (`stage_1`..`stage_8` Boss): distinguish unlocked/repeatable stages from locked ones, showing enemy squad, reward drop rate, and `escape_probability: 1.0`.
  - Pre-battle modal to choose 3 active cards and 2 reserve cards from the valid team $\rightarrow$ `POST /duels`.
- [ ] `/duel/[id]` (**US-19, US-20, US-21, US-22, US-25**):
  - Render the arena exclusively from the **`DuelStateSnapshot`** JSON payload (`player_active`, `player_reserve`, `enemy_active`, `enemy_reserve`, `hp/max_hp` HP bars, `player_faction_bonus_active` badge, combat log).
  - Adapt visible controls to the `fsm_state` field:
    - `PlayerTurn`: attacker/target selection (`ATTACK`), active/reserve swap (`SWAP_CARD`), `ESCAPE` button (100% guaranteed escape).
    - `WaitReplacement`: highlight player KO slots and allow only `CHOOSE_CARD` from living reserve (or `ESCAPE`).
    - `GameOver`: display outcome (`win` / `loss` / `escaped`), any obtained reward card (`reward_card`), and next stage unlock (`unlocked_stage`).
- [ ] `/history` & `/history/[id]` (**US-23, US-24**):
  - List of completed encounters and detailed statistics page.

## 4. Verification & Testing
- [ ] Run `cd src/frontend && npm run check && npm run build`.
- [ ] Verify isolated startup of the standalone container without the backend Compose network and the full gameplay flow against `https://localhost:8443`.

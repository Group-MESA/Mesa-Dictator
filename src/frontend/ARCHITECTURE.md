# Standalone Frontend — Architecture

The **Monster Tamers** frontend is a standalone **SvelteKit 5 + TypeScript + Tailwind CSS v4** single-page web client deployed outside the backend Docker Compose network. It acts strictly as a presentation layer: all authentication, deck validation, combat resolution, drop rates, and crash-safe persistence live in the backend microservices behind the API Gateway.

![Standalone Frontend Internal Architecture](./architecture.svg)

---

## 1. Architectural Boundaries & Responsibilities

- **Strict Network Isolation**: Runs on port `4173` outside `mesa_backend_net`. It never connects directly to `registration` (`:8001`), `login` (`:8002`), `cards_team` (`:8003`), `duels` (`:8004`), `logger` (`:8005`), or any database container.
- **Single Backend Entry Point**: Every API call and card artwork request targets `PUBLIC_API_BASE_URL` (default `https://localhost:8443/api/v1`) exposed by the **API Gateway**.
- **Zero Game Logic**: Damage formulas, faction bonuses, passive effects, encounter unlocking, and RNG rewards are never calculated in the browser. The arena UI renders authoritative `DuelStateSnapshot` JSON objects returned by `duels`.
- **Non-Root Container**: Built from `node:22.11.0-alpine` running as `appuser` (UID `10001`) with a built-in container healthcheck (`Dockerfile`).

---

## 2. Internal Modules

| Path | Responsibility |
| :--- | :--- |
| [`src/routes/+layout.svelte`](./src/routes/+layout.svelte) | Application shell: responsive navigation bar, authenticated username display, global Sign Out action, and Tailwind v4 dark theme. |
| [`src/lib/stores/auth.svelte.ts`](./src/lib/stores/auth.svelte.ts) | Svelte 5 rune store (`$state` / `$derived`) synchronizing `access_token`, `username`, and `expiresAt` with tab-scoped `window.sessionStorage`. |
| [`src/lib/api/client.ts`](./src/lib/api/client.ts) | Central `apiFetch<T>()` wrapper, structured `ApiError`, natural-language `formatFriendlyError()` mapper, and typed facades (`authApi`, `playerApi`, `cardsApi`, `teamApi`, `duelsApi`). |
| [`src/lib/types/api.ts`](./src/lib/types/api.ts) | TypeScript interfaces mirroring the Gateway OpenAPI 3.1 contract (`DuelStateSnapshot`, `CardCatalogItem`, `OwnedCardItem`, `EncounterSummary`, etc.). |
| [`src/lib/components/CardTile.svelte`](./src/lib/components/CardTile.svelte) | Reusable card renderer displaying faction badge, level, HP/ATK/DEF/Charisma stats, passive tooltip, and `object-contain object-top` artwork framing. |
| [`vite.config.ts`](./vite.config.ts) | Configures SvelteKit 5 runes mode, Tailwind v4 plugin, strict port `4173` (to match Gateway CORS), and automatic local HTTPS when `secrets/gateway.{crt,key}` are present. |

---

## 3. Route Map & User Flows

| Route | Purpose | Gateway Endpoints Used |
| :--- | :--- | :--- |
| `/` | Game landing screen introducing factions, campaign, and quick links | None (public static view) |
| `/register` | New tamer sign-up with password visibility toggle | `POST /auth/register` |
| `/login` | OAuth2 Password Grant sign-in + onboarding/active-duel redirect | `POST /auth/token`, `GET /player/profile`, `GET /duels/active` |
| `/onboarding` | One-time `DX` / `SX` faction pick + auto-equip of 5 starter cards | `POST /player/initialize`, `PUT /team` |
| `/profile` | Tamer stats, avatar preview & upload (`PNG`/`JPEG`, max 2 MiB) | `GET /player/profile`, `GET/PUT /player/avatar` |
| `/cards` | Public catalog browser with level & faction filters | `GET /cards`, `GET /cards/{id}/image` |
| `/collection` | Player's owned card instances | `GET /collection` |
| `/team` | Interactive 5-card team builder with live validation | `GET /team`, `PUT /team`, `POST /team/validate` |
| `/encounters` | 8-stage linear campaign map, active duel banner, and deployment selector (remembers last 3 active + 2 reserve in `localStorage`) | `GET /encounters`, `GET /duels/active`, `POST /duels` |
| `/duel/[id]` | Turn-based 3v3+2 arena: `ATTACK` (remembers last attacker), `SWAP_CARD`, `CHOOSE_CARD` replacement modal, guaranteed `ESCAPE`, and victory/reward banner | `GET /duels/{id}`, `POST /duels/{id}/action` |
| `/history`, `/history/[id]` | Paginated battle history and completed duel summary | `GET /duels/history`, `GET /duels/history/{id}` |

---

## 4. Security, Session Lifecycle & Crash Recovery

1. **Tab-Scoped Token Storage**: Access tokens live in `sessionStorage` (cleared automatically when the browser tab closes) rather than persistent `localStorage`.
2. **Automatic `401` Handling**: Any authenticated request that receives HTTP `401` immediately invokes `authStore.clearSession()` and redirects the user to `/login`, ensuring revoked or expired JWTs cannot linger in UI state.
3. **Graceful Sign-Out**: Clicking **Sign Out** calls `POST /api/v1/auth/logout` to revoke the token `jti` on the `login` service and evict the Gateway's active-session cache, then always clears local state even if the token already expired.
4. **Natural-Language Errors**: Raw backend error codes (`CARD_NOT_OWNED`, `STAGE_LOCKED`, `RATE_LIMIT_EXCEEDED`, etc.) and TLS/network failures are translated into readable messages by `formatFriendlyError()`.
5. **US-25 Duel Resumption**: On reload or reconnect, `/encounters` and `/login` query `GET /api/v1/duels/active`; if an unfinished duel exists, the player is routed straight back to `/duel/{duel_id}` with the latest persisted `DuelStateSnapshot`.

---

## 5. Verification

Automated checks run locally via `make test-frontend` and in CI (`frontend-check` job):
- **`npm run check`**: `svelte-kit sync` + `svelte-check` TypeScript verification (`0` errors).
- **`npm test`**: Vitest (`jsdom`) unit tests covering `authStore` hydration/persistence, Bearer header injection, `401` session clearing, and error formatting.
- **`npm run build`**: Full Vite production bundle verification.

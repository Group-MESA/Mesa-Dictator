# Bruno Component Tests — Cards & Team Service (`src/backend/cards_team/tests/component`)

Isolated component test suite for the **`cards_team`** service (`https://localhost:8003`) with full coverage (`2xx` and `4xx`) across all 15 endpoints defined in [docs/openapi/cards_team.yaml](../../../../../docs/openapi/cards_team.yaml).

---

## 1. Endpoint Coverage (`01` → `36`)

| Endpoint | `2xx` Tests | `4xx` Tests |
| :--- | :--- | :--- |
| `GET /health` | `01-health-200` | `02-health-405-invalid-method` |
| `GET /cards` | `03-cards-200-list` | `04-cards-422-invalid-filter` |
| `GET /cards/{card_id}` | `05-card-detail-200` | `06-card-detail-404` |
| `GET /cards/{card_id}/image` | `07-card-image-200` | `08-card-image-404` |
| `GET /player/profile` | `10-profile-200-before-init` | `09-profile-401-unauthorized` |
| `POST /player/initialize` | `12-initialize-201` | `11-initialize-422-invalid-faction`, `13-initialize-409-duplicate` |
| `GET /player/avatar` | `17-avatar-get-200` | `14-avatar-get-404-not-set` |
| `PUT /player/avatar` | `16-avatar-put-200-valid-png` | `15-avatar-put-400-invalid-magic` |
| `GET /collection` | `19-collection-200` | `18-collection-401-unauthorized` |
| `GET /team` | `21-team-get-200` | `20-team-get-401-unauthorized` |
| `POST /team/validate` | `23-team-validate-200-invalid-reason`, `24-team-validate-200-valid` | `22-team-validate-401-unauthorized` |
| `PUT /team` | `27-team-put-200` | `25-team-put-422-invalid-size`, `26-team-put-403-not-owned` |
| `GET /internal/players/{user_id}/battle-context` | `29-internal-battle-context-200` | `28-internal-battle-context-403` |
| `POST /internal/players/{user_id}/rewards` | `32-internal-rewards-200-win` | `30-internal-rewards-403`, `31-internal-rewards-422-boss-card` |
| `PATCH /team/swap` | `34-team-swap-200` | `33-team-swap-403-not-owned` |
| `GET /internal/logs` | `36-internal-logs-200` | `35-internal-logs-403` |

---

## 2. Automated Execution (Single Command)

The [`run_component_tests.sh`](./run_component_tests.sh) script automatically handles the entire isolated setup (CA + ephemeral TLS certificates, `RS256` JWT keys, temporary SQLite DB, Uvicorn HTTPS startup, running all 36 requests via `bru` or `npx @usebruno/cli`, and final cleanup):

```bash
# From the repository root
./src/backend/cards_team/tests/component/run_component_tests.sh

# Optional: custom port or JSON report export
./src/backend/cards_team/tests/component/run_component_tests.sh --port 18003 --output /tmp/cards_team_report.json

# Optional: keep the HTTPS server running and print variables for Bruno Desktop GUI
./src/backend/cards_team/tests/component/run_component_tests.sh --keep-alive
```

# Bruno Component Tests — Cards & Team Service (`src/backend/cards_team/tests/component`)

Suite di component test isolati per il servizio **`cards_team`** (`https://localhost:8003`) con copertura completa (`2xx` e `4xx`) su tutti i 15 endpoint definiti in [docs/openapi/cards_team.yaml](../../../../docs/openapi/cards_team.yaml).

---

## 1. Copertura Endpoint (`01` → `36`)

| Endpoint | Test `2xx` | Test `4xx` |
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

## 2. Esecuzione Automatica (Un Solo Comando)

Lo script [`run_component_tests.sh`](./run_component_tests.sh) gestisce automaticamente tutto il setup isolato (CA + certificati TLS effimeri, chiavi JWT `RS256`, DB SQLite temporaneo, avvio Uvicorn HTTPS, esecuzione di tutte le 36 richieste con `bru` o `npx @usebruno/cli` e pulizia finale):

```bash
# Dalla root del repository
./src/backend/cards_team/tests/component/run_component_tests.sh

# Opzionale: porta custom o export report JSON
./src/backend/cards_team/tests/component/run_component_tests.sh --port 18003 --output /tmp/cards_team_report.json

# Opzionale: lascia il server HTTPS attivo e stampa le variabili per Bruno Desktop GUI
./src/backend/cards_team/tests/component/run_component_tests.sh --keep-alive
```

# Bruno Component Tests — Duels Service (`src/backend/duels/tests/component`)

Suite di component test isolati per **`duels`** (`https://localhost:8004`) con copertura `2xx` e `4xx` su tutti i 9 endpoint di [docs/openapi/duels.yaml](../../../../docs/openapi/duels.yaml).

## Esecuzione Automatica (Un Solo Comando)

Lo script [`run_component_tests.sh`](./run_component_tests.sh) avvia automaticamente un mini-Redis locale, lo stub HTTPS di `cards_team` ([`stub_cards_team.py`](./stub_cards_team.py)), l'istanza HTTPS isolata di `duels` con certificati/JWT effimeri, esegue tutte le **27 richieste (`01` → `27`)** e ripulisce tutto al termine:

```bash
# Dalla root del repository
./src/backend/duels/tests/component/run_component_tests.sh

# Modalità Bruno Desktop GUI
./src/backend/duels/tests/component/run_component_tests.sh --keep-alive
```

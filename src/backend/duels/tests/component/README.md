# Bruno Component Tests — Duels Service (`src/backend/duels/tests/component`)

Isolated component test suite for **`duels`** (`https://localhost:8004`) with `2xx` and `4xx` coverage across all 9 endpoints in [docs/openapi/duels.yaml](../../../../../docs/openapi/duels.yaml).

## Automated Execution (Single Command)

The [`run_component_tests.sh`](./run_component_tests.sh) script automatically starts a local mini-Redis, the HTTPS stub for `cards_team` ([`stub_cards_team.py`](./stub_cards_team.py)), the isolated HTTPS `duels` instance with ephemeral certificates/JWT keys, runs all **27 requests (`01` → `27`)**, and cleans everything up afterward:

```bash
# From the repository root
./src/backend/duels/tests/component/run_component_tests.sh

# Bruno Desktop GUI mode
./src/backend/duels/tests/component/run_component_tests.sh --keep-alive
```

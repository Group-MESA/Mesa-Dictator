# Exported Bruno Collections (JSON) — Monster Tamers (MESA Group)

This directory contains the official Bruno Collection JSON exports (Bruno Collection v1 format, validated against `@usebruno/schema`) generated from the source `.bru` test collections in the repository.

## Exported Collections

| Export File | Source Collection | Scope | Requests |
| :--- | :--- | :--- | :---: |
| [`integration-gateway.json`](./integration-gateway.json) | `tests/integration/bruno/` | End-to-End Integration via API Gateway (`https://localhost:8443`) | 30 |
| [`component-registration.json`](./component-registration.json) | `src/backend/registration/tests/component/` | Isolated Component Tests (`registration:8001`) | 16 |
| [`component-login.json`](./component-login.json) | `src/backend/login/tests/component/` | Isolated Component Tests (`login:8002`) | 20 |
| [`component-cards_team.json`](./component-cards_team.json) | `src/backend/cards_team/tests/component/` | Isolated Component Tests (`cards_team:8003`) | 36 |
| [`component-duels.json`](./component-duels.json) | `src/backend/duels/tests/component/` | Isolated Component Tests (`duels:8004`) | 27 |
| [`component-logger.json`](./component-logger.json) | `src/backend/logger/tests/component/` | Isolated Component Tests (`logger:8005`) | 9 |

**Total**: 6 collections, **138 requests** (covering both valid `2xx` and invalid `4xx` cases with status and payload assertions).

## Importing into Bruno GUI

1. Open **Bruno** → **Import Collection** → **Bruno Collection** and select any JSON file in this directory.
2. Select the `local` environment and, if running against the local self-signed HTTPS stack, configure `./secrets/ca.crt` in Bruno's TLS settings (or disable SSL verification for `localhost` only).
3. **Multipart fixture note**: requests uploading `fixtures/avatar.png` (or `fixtures/invalid.txt` in `component-cards_team.json`) reference relative `fixtures/...` paths. When importing a standalone JSON into a new Bruno folder, copy the matching `fixtures/` directory from the source collection (e.g., `tests/integration/bruno/fixtures/`) into the imported folder, or run directly via the automated CLI runners below.

## Running via CLI

```bash
# End-to-end integration collection against the running Docker Compose Gateway
./scripts/run_tests.sh integration --bruno-only

# Individual or all 5 isolated microservice component suites
./scripts/run_tests.sh component all
```

# Bruno Integration Tests (`tests/integration/bruno`)

End-to-end Bruno collection running exclusively against the API Gateway (`https://localhost:8443`) with the full Docker Compose backend stack up.

## Coverage (30 requests, `01` -> `30`)
- Gateway health, security headers, and public catalog (`01`..`05`)
- Auth protection, registration, duplicate conflict, OAuth2 token login, session check (`06`..`12`)
- Player initialization (`DX` + 5 Lv.1 starters), profile, PNG avatar upload/download (`13`..`16`)
- Collection, team validation & team save (`17`..`19`)
- Campaign encounters (8 stages + Boss Gabibbo), locked stage rejection, duel start, `GET /duels/active`, `ATTACK`, guaranteed `ESCAPE`, duel history & detail (`20`..`27`)
- Logout JWT revocation and `401` enforcement across Gateway -> Login & downstream services (`28`..`30`)

## Run
```bash
# With the Docker Compose backend stack already running
./scripts/run_tests.sh integration --bruno-only
# Or directly:
./tests/integration/run_integration_tests.sh
```

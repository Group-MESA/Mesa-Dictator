# Bootstrap MongoDB Non-Root (`src/backend/logger/db/`)

Questa directory contiene lo script di inizializzazione del datastore dedicato **`logger-mongo`** (`mongo:8.0.4`).

## File

- **[init-logger-user.sh](./init-logger-user.sh)**: crea in modo idempotente l'utente applicativo non-root (`MONGO_APP_USERNAME`, default `logger_user`) con ruolo minimo **`readWrite`** sul database `MONGO_DB` (`mesa_logs`).

## Perché serve

L'immagine ufficiale `mongo:8.0.4` crea automaticamente solo l'utente amministratore root (`MONGO_INITDB_ROOT_USERNAME`). Per rispettare il principio del minimo privilegio richiesto dal progetto, il microservizio `logger` non deve connettersi come root ma tramite un utente dedicato limitato al solo database `mesa_logs`.

## Come funziona

1. `compose.yaml` monta `./src/backend/logger/db/init-logger-user.sh` in sola lettura dentro il container `logger-mongo` al path `/docker-entrypoint-initdb.d/init-logger-user.sh`.
2. L'entrypoint ufficiale di MongoDB esegue automaticamente lo script alla **prima inizializzazione** del volume `logger_mongo_data`.
3. Lo script valida la presenza di `MONGO_DB`, `MONGO_APP_USERNAME` e `MONGO_APP_PASSWORD` (caricati da `secrets/backend.env`), si autentica con le credenziali root se presenti, verifica `targetDb.getUser(appUsername)` e crea l'utente solo se assente.
4. Per sicurezza, la heredoc verso `mongosh` è quotata (`<<'EOF'`) in modo che le credenziali siano lette da `process.env` senza interpolazione inline nel codice JavaScript.

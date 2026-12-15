# Non-Root MongoDB Bootstrap (`src/backend/logger/db/`)

This directory contains the initialization script for the dedicated **`logger-mongo`** datastore (`mongo:8.0.4`).

## Files

- **[init-logger-user.sh](./init-logger-user.sh)**: idempotently creates the non-root application user (`MONGO_APP_USERNAME`, default `logger_user`) with minimal **`readWrite`** role on the `MONGO_DB` (`mesa_logs`) database.

## Why It's Needed

The official `mongo:8.0.4` image automatically creates only the root admin user (`MONGO_INITDB_ROOT_USERNAME`). To follow the project's least-privilege principle, the `logger` microservice must not connect as root, but through a dedicated user restricted to the `mesa_logs` database only.

## How It Works

1. `compose.yaml` mounts `./src/backend/logger/db/init-logger-user.sh` read-only inside the `logger-mongo` container at `/docker-entrypoint-initdb.d/init-logger-user.sh`.
2. The official MongoDB entrypoint automatically runs the script on the **first initialization** of the `logger_mongo_data` volume.
3. The script validates the presence of `MONGO_DB`, `MONGO_APP_USERNAME`, and `MONGO_APP_PASSWORD` (loaded from `secrets/backend.env`), authenticates with root credentials if present, checks `targetDb.getUser(appUsername)`, and creates the user only if absent.
4. For security, the heredoc passed to `mongosh` is quoted (`<<'EOF'`) so credentials are read from `process.env` without inline interpolation in JavaScript code.

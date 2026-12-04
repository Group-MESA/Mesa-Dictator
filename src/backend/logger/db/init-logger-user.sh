#!/usr/bin/env bash
# Idempotently create the non-root MongoDB application user for the logger service.
# Executed automatically by the official mongo:8.0.4 entrypoint during first-time
# database initialization from /docker-entrypoint-initdb.d/.

set -euo pipefail

# Validate that required target database and application user variables are present.
if [[ -z "${MONGO_DB:-}" ]]; then
    echo "Error: MONGO_DB environment variable must be set." >&2
    exit 1
fi

if [[ -z "${MONGO_APP_USERNAME:-}" || -z "${MONGO_APP_PASSWORD:-}" ]]; then
    echo "Error: MONGO_APP_USERNAME and MONGO_APP_PASSWORD must be set." >&2
    exit 1
fi

# Build mongosh arguments. Authenticate as the root user when root credentials are provided.
mongosh_args=(--quiet)
if [[ -n "${MONGO_INITDB_ROOT_USERNAME:-}" && -n "${MONGO_INITDB_ROOT_PASSWORD:-}" ]]; then
    mongosh_args+=(
        --username "${MONGO_INITDB_ROOT_USERNAME}"
        --password "${MONGO_INITDB_ROOT_PASSWORD}"
        --authenticationDatabase admin
    )
fi

# Execute the user provisioning script via a single-quoted heredoc so credentials
# are read from process.env inside mongosh instead of being interpolated into JS source.
mongosh "${mongosh_args[@]}" <<'EOF'
const targetDbName = process.env.MONGO_DB || "mesa_logs";
const appUsername = process.env.MONGO_APP_USERNAME;
const appPassword = process.env.MONGO_APP_PASSWORD;

if (!appUsername || !appPassword) {
  throw new Error("MONGO_APP_USERNAME and MONGO_APP_PASSWORD must be set.");
}

// Switch to the logger database where the application user is scoped.
const targetDb = db.getSiblingDB(targetDbName);

// Create the non-root application user only if it does not already exist.
const existingUser = targetDb.getUser(appUsername);
if (existingUser === null) {
  targetDb.createUser({
    user: appUsername,
    pwd: appPassword,
    roles: [{ role: "readWrite", db: targetDbName }],
  });
  print(`Created MongoDB user '${appUsername}' on database '${targetDbName}'.`);
} else {
  print(`MongoDB user '${appUsername}' already exists on database '${targetDbName}'.`);
}
EOF

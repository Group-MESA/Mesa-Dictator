#!/usr/bin/env bash
# Create the non-root MongoDB user for the logger service on initial DB setup.

set -euo pipefail

if [[ -z "${MONGO_DB:-}" ]]; then
    echo "Error: MONGO_DB environment variable must be set." >&2
    exit 1
fi

if [[ -z "${MONGO_APP_USERNAME:-}" || -z "${MONGO_APP_PASSWORD:-}" ]]; then
    echo "Error: MONGO_APP_USERNAME and MONGO_APP_PASSWORD must be set." >&2
    exit 1
fi

# Authenticate as root when root credentials are provided.
mongosh_args=(--quiet)
if [[ -n "${MONGO_INITDB_ROOT_USERNAME:-}" && -n "${MONGO_INITDB_ROOT_PASSWORD:-}" ]]; then
    mongosh_args+=(
        --username "${MONGO_INITDB_ROOT_USERNAME}"
        --password "${MONGO_INITDB_ROOT_PASSWORD}"
        --authenticationDatabase admin
    )
fi

# Use a quoted heredoc so credentials come from process.env instead of shell interpolation.
mongosh "${mongosh_args[@]}" <<'EOF'
const targetDbName = process.env.MONGO_DB || "mesa_logs";
const appUsername = process.env.MONGO_APP_USERNAME;
const appPassword = process.env.MONGO_APP_PASSWORD;

if (!appUsername || !appPassword) {
  throw new Error("MONGO_APP_USERNAME and MONGO_APP_PASSWORD must be set.");
}

const targetDb = db.getSiblingDB(targetDbName);

// Create the app user if it does not exist yet.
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

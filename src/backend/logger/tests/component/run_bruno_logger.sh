#!/usr/bin/env bash
# End-to-end runner for the isolated logger Bruno component test suite (01..09).
# Starts an ephemeral MongoDB container, the HTTPS stub target, and the logger
# service, mints an RS256 access JWT, executes Bruno CLI, and cleans up on exit.

set -euo pipefail

# Resolve script directory and repository root regardless of current working directory.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../../../.." && pwd)"

# Configurable ports and test subject matching DEFAULT_USER_A in stub_target.py.
MONGO_PORT="${MONGO_PORT:-27017}"
STUB_PORT="${STUB_PORT:-9443}"
LOGGER_PORT="${LOGGER_PORT:-8005}"
JWT_SUB="11111111-1111-1111-1111-111111111111"
MONGO_CONTAINER="logger-mongo-bruno-$$"

STUB_PID=""
LOGGER_PID=""
TMP_DIR="$(mktemp -d)"

# Stop background processes, remove temporary container, and delete temp dir on exit.
cleanup() {
    local exit_code=$?
    set +e
    if [[ -n "${LOGGER_PID}" ]]; then
        kill "${LOGGER_PID}" >/dev/null 2>&1 || true
        wait "${LOGGER_PID}" >/dev/null 2>&1 || true
    fi
    if [[ -n "${STUB_PID}" ]]; then
        kill "${STUB_PID}" >/dev/null 2>&1 || true
        wait "${STUB_PID}" >/dev/null 2>&1 || true
    fi
    if [[ ${#DOCKER_CMD[@]} -gt 0 ]]; then
        "${DOCKER_CMD[@]}" rm -f "${MONGO_CONTAINER}" >/dev/null 2>&1 || true
    fi
    rm -rf "${TMP_DIR}"
    exit "${exit_code}"
}

# Resolve Docker command cleanly even when desktop credential helper is missing.
DOCKER_CMD=(docker)
if [[ -f "${HOME}/.docker/config.json" ]] \
    && grep -q '"credsStore":[[:space:]]*"desktop"' "${HOME}/.docker/config.json" \
    && ! command -v docker-credential-desktop >/dev/null 2>&1; then
    mkdir -p "${TMP_DIR}/docker-cfg"
    DOCKER_CMD=(docker --config "${TMP_DIR}/docker-cfg")
fi

trap cleanup EXIT INT TERM

# Validate required CLI tools before launching any background resources.
for tool in docker uv; do
    if ! command -v "${tool}" >/dev/null 2>&1; then
        echo "ERROR: Required command '${tool}' not found on PATH." >&2
        exit 1
    fi
done

# Locate Bruno CLI from repository node_modules, PATH, or fall back to npx.
if [[ -x "${REPO_ROOT}/node_modules/.bin/bru" ]]; then
    BRU_CMD=("${REPO_ROOT}/node_modules/.bin/bru")
elif command -v bru >/dev/null 2>&1; then
    BRU_CMD=("$(command -v bru)")
elif command -v npx >/dev/null 2>&1; then
    BRU_CMD=(npx --yes @usebruno/cli)
else
    echo "ERROR: Neither 'bru' nor 'npx' found on PATH. Install @usebruno/cli with npm first." >&2
    exit 1
fi

# Verify all generated secrets and MongoDB init script exist locally.
SECRETS_DIR="${REPO_ROOT}/secrets"
INIT_SCRIPT="${REPO_ROOT}/src/backend/logger/db/init-logger-user.sh"
REQUIRED_FILES=(
    "${SECRETS_DIR}/backend.env"
    "${SECRETS_DIR}/ca.crt"
    "${SECRETS_DIR}/gateway.crt"
    "${SECRETS_DIR}/gateway.key"
    "${SECRETS_DIR}/logger.crt"
    "${SECRETS_DIR}/logger.key"
    "${SECRETS_DIR}/jwt_private.pem"
    "${SECRETS_DIR}/jwt_public.pem"
    "${INIT_SCRIPT}"
)
for required_file in "${REQUIRED_FILES[@]}"; do
    if [[ ! -f "${required_file}" ]]; then
        echo "ERROR: Missing required file: ${required_file}" >&2
        echo "Run ./scripts/generate_secrets.sh first to generate ./secrets/." >&2
        exit 1
    fi
done

# Load generated environment secrets (tokens and MongoDB credentials) without printing them.
set -a
# shellcheck source=/dev/null
source "${SECRETS_DIR}/backend.env"
set +a

# Build a host-reachable MongoDB URI using the non-root application user credentials.
LOCAL_MONGO_URI="$(cd "${REPO_ROOT}" && TARGET_MONGO_PORT="${MONGO_PORT}" uv run python -c '
import os
from urllib.parse import quote_plus

user = quote_plus(os.environ["MONGO_APP_USERNAME"])
password = quote_plus(os.environ["MONGO_APP_PASSWORD"])
db = os.environ["MONGO_DB"]
port = os.environ["TARGET_MONGO_PORT"]
print(f"mongodb://{user}:{password}@127.0.0.1:{port}/{db}?authSource={db}")
')"

echo "[1/5] Starting ephemeral MongoDB container (${MONGO_CONTAINER} on 127.0.0.1:${MONGO_PORT})..."
"${DOCKER_CMD[@]}" run -d --rm \
    --name "${MONGO_CONTAINER}" \
    --user mongodb \
    -p "127.0.0.1:${MONGO_PORT}:27017" \
    --env-file "${SECRETS_DIR}/backend.env" \
    -v "${INIT_SCRIPT}:/docker-entrypoint-initdb.d/init-logger-user.sh:ro" \
    mongo:8.0.4 >/dev/null

# Wait until non-root logger_user succeeds on TCP ping (proves init-logger-user.sh finished).
echo "[2/5] Waiting for MongoDB bootstrap and non-root user readiness..."
mongo_ready=false
for _ in $(seq 1 45); do
    if TARGET_URI="${LOCAL_MONGO_URI}" TARGET_DB="${MONGO_DB}" \
        bash -c 'cd "'"${REPO_ROOT}"'" && uv run python -c "
import os, pymongo
client = pymongo.MongoClient(os.environ[\"TARGET_URI\"], serverSelectionTimeoutMS=1000)
client[os.environ[\"TARGET_DB\"]].command(\"ping\")
" >/dev/null 2>&1'; then
        mongo_ready=true
        break
    fi
    sleep 1
done
if [[ "${mongo_ready}" != "true" ]]; then
    echo "ERROR: MongoDB failed to become ready within 45s. Container logs:" >&2
    "${DOCKER_CMD[@]}" logs "${MONGO_CONTAINER}" >&2 || true
    exit 1
fi

# Start the isolated HTTPS stub target serving GET /internal/logs.
echo "[3/5] Starting HTTPS stub_target on 127.0.0.1:${STUB_PORT}..."
(
    cd "${REPO_ROOT}"
    STUB_INTERNAL_TOKEN="${INTERNAL_SERVICE_TOKEN}" \
    TLS_CERT_PATH="${SECRETS_DIR}/gateway.crt" \
    TLS_KEY_PATH="${SECRETS_DIR}/gateway.key" \
    STUB_PORT="${STUB_PORT}" \
    exec uv run python src/backend/logger/tests/component/stub_target.py
) > "${TMP_DIR}/stub.log" 2>&1 &
STUB_PID=$!

# Poll the stub /health endpoint over HTTPS verified by the root CA.
stub_ready=false
for _ in $(seq 1 20); do
    if ! kill -0 "${STUB_PID}" >/dev/null 2>&1; then
        break
    fi
    if CA_CERT="${SECRETS_DIR}/ca.crt" STUB_URL="https://127.0.0.1:${STUB_PORT}/health" \
        bash -c 'cd "'"${REPO_ROOT}"'" && uv run python -c "
import os, ssl, urllib.request
ctx = ssl.create_default_context(cafile=os.environ[\"CA_CERT\"])
with urllib.request.urlopen(os.environ[\"STUB_URL\"], context=ctx, timeout=1) as resp:
    assert resp.status == 200
" >/dev/null 2>&1'; then
        stub_ready=true
        break
    fi
    sleep 1
done
if [[ "${stub_ready}" != "true" ]]; then
    echo "ERROR: HTTPS stub_target failed to start. Logs:" >&2
    cat "${TMP_DIR}/stub.log" >&2 || true
    exit 1
fi

# Start logger HTTPS service with background polling disabled so 04-poll-now-200 runs cleanly.
echo "[4/5] Starting logger service on https://localhost:${LOGGER_PORT}..."
(
    cd "${REPO_ROOT}"
    MONGO_URI="${LOCAL_MONGO_URI}" \
    MONGO_DB="${MONGO_DB}" \
    CA_CERT_PATH="${SECRETS_DIR}/ca.crt" \
    JWT_PUBLIC_KEY_PATH="${SECRETS_DIR}/jwt_public.pem" \
    INTERNAL_SERVICE_TOKEN="${INTERNAL_SERVICE_TOKEN}" \
    POLL_TARGETS="gateway=https://127.0.0.1:${STUB_PORT}" \
    ENABLE_BACKGROUND_POLLER="false" \
    exec uv run python -m uvicorn src.backend.logger.app.main:app \
        --host 127.0.0.1 --port "${LOGGER_PORT}" \
        --ssl-certfile "${SECRETS_DIR}/logger.crt" \
        --ssl-keyfile "${SECRETS_DIR}/logger.key"
) > "${TMP_DIR}/logger.log" 2>&1 &
LOGGER_PID=$!

# Wait until logger /health responds 200 OK with mongodb_connected=True.
logger_ready=false
for _ in $(seq 1 20); do
    if ! kill -0 "${LOGGER_PID}" >/dev/null 2>&1; then
        break
    fi
    if CA_CERT="${SECRETS_DIR}/ca.crt" LOGGER_URL="https://localhost:${LOGGER_PORT}/health" \
        bash -c 'cd "'"${REPO_ROOT}"'" && uv run python -c "
import json, os, ssl, urllib.request
ctx = ssl.create_default_context(cafile=os.environ[\"CA_CERT\"])
with urllib.request.urlopen(os.environ[\"LOGGER_URL\"], context=ctx, timeout=1) as resp:
    payload = json.loads(resp.read().decode(\"utf-8\"))
    assert resp.status == 200 and payload.get(\"mongodb_connected\") is True
" >/dev/null 2>&1'; then
        logger_ready=true
        break
    fi
    sleep 1
done
if [[ "${logger_ready}" != "true" ]]; then
    echo "ERROR: logger service failed to become healthy. Logs:" >&2
    cat "${TMP_DIR}/logger.log" >&2 || true
    exit 1
fi

# Mint an ephemeral RS256 access JWT matching STUB_USER_A without printing it to stdout.
ACCESS_TOKEN="$(cd "${REPO_ROOT}" && JWT_PRIV="${SECRETS_DIR}/jwt_private.pem" JWT_SUB_VAL="${JWT_SUB}" uv run python -c '
import datetime, os, pathlib, jwt
now = datetime.datetime.now(datetime.timezone.utc)
priv_pem = pathlib.Path(os.environ["JWT_PRIV"]).read_text(encoding="utf-8")
token = jwt.encode(
    {
        "sub": os.environ["JWT_SUB_VAL"],
        "token_type": "access",
        "iat": now,
        "exp": now + datetime.timedelta(minutes=30),
    },
    priv_pem,
    algorithm="RS256",
)
print(token)
')"

# Execute the Bruno component collection and return its exit code after trap cleanup.
echo "[5/5] Running Bruno logger component suite (01..09)..."
set +e
(
    cd "${SCRIPT_DIR}"
    "${BRU_CMD[@]}" run \
        --env local \
        --cacert "${SECRETS_DIR}/ca.crt" \
        --env-var "base_url=https://localhost:${LOGGER_PORT}" \
        --env-var "internal_token=${INTERNAL_SERVICE_TOKEN}" \
        --env-var "access_token=${ACCESS_TOKEN}" \
        --env-var "jwt_sub=${JWT_SUB}" \
        "$@"
)
BRU_EXIT=$?
set -e

exit "${BRU_EXIT}"

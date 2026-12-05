#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
INTEGRATION_DIR="${SCRIPT_DIR}/integration"
BASE_URL="${BASE_URL:-https://localhost:8443}"
CA_CERT="${CA_CERT:-${REPO_ROOT}/secrets/ca.crt}"

if command -v bru >/dev/null 2>&1; then
  BRU_CMD=(bru)
elif command -v npx >/dev/null 2>&1; then
  BRU_CMD=(npx --yes @usebruno/cli)
else
  echo "ERROR: neither 'bru' nor 'npx' found on PATH." >&2
  exit 1
fi

CURL_TLS_ARGS=()
BRU_TLS_ARGS=()
if [[ -f "${CA_CERT}" ]]; then
  export NODE_EXTRA_CA_CERTS="${CA_CERT}"
  CURL_TLS_ARGS=(--cacert "${CA_CERT}")
  BRU_TLS_ARGS=(--cacert "${CA_CERT}")
else
  echo "WARNING: ${CA_CERT} not found; falling back to --insecure for local TLS."
  CURL_TLS_ARGS=(-k)
  BRU_TLS_ARGS=(--insecure)
fi

echo "[integration] Checking Gateway health at ${BASE_URL}/health..."
if ! curl -fsS "${CURL_TLS_ARGS[@]}" "${BASE_URL}/health" >/dev/null; then
  echo "ERROR: Gateway is not reachable at ${BASE_URL}/health. Run 'docker compose up --build -d' first." >&2
  exit 1
fi

echo "[integration] Running Bruno integration suite against ${BASE_URL}..."
cd "${INTEGRATION_DIR}"
exec "${BRU_CMD[@]}" run --env local "${BRU_TLS_ARGS[@]}" --env-var "base_url=${BASE_URL}" "$@"

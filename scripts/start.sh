#!/usr/bin/env bash
# Run pre-flight checks and start both backend (Docker Compose) and frontend (HTTPS) servers.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

MODE="dev"
SKIP_CHECKS=false

for arg in "$@"; do
  case "${arg}" in
    --preview) MODE="preview" ;;
    --skip-checks) SKIP_CHECKS=true ;;
    -h|--help)
      echo "Usage: ./scripts/start.sh [--preview] [--skip-checks]"
      echo "  --preview      Build and serve production preview instead of Vite dev server"
      echo "  --skip-checks  Skip frontend svelte-check before starting"
      exit 0
      ;;
    *)
      echo "Unknown option: ${arg}" >&2
      exit 1
      ;;
  esac
done

echo "[1/5] Checking required tools (docker, docker compose, node, npm)..."
for cmd in docker node npm; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "ERROR: '${cmd}' is required but not found on PATH." >&2
    exit 1
  fi
done

if ! docker compose version >/dev/null 2>&1; then
  echo "ERROR: 'docker compose' v2 plugin is required." >&2
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo "ERROR: Docker daemon is not running. Start Docker and try again." >&2
  exit 1
fi

echo "[2/5] Checking TLS certificates and secrets (./secrets/)..."
if [[ ! -f "${REPO_ROOT}/secrets/gateway.crt" || ! -f "${REPO_ROOT}/secrets/gateway.key" ]]; then
  echo "Secrets missing; generating local TLS certificates and secrets..."
  "${REPO_ROOT}/scripts/generate_secrets.sh"
fi

echo "[3/5] Checking frontend dependencies..."
if [[ ! -d "${REPO_ROOT}/src/frontend/node_modules" ]]; then
  echo "Installing frontend npm dependencies..."
  if [[ -f "${REPO_ROOT}/src/frontend/package-lock.json" ]]; then
    npm --prefix "${REPO_ROOT}/src/frontend" ci --no-audit --no-fund
  else
    npm --prefix "${REPO_ROOT}/src/frontend" install --no-audit --no-fund
  fi
fi

if [[ "${SKIP_CHECKS}" == "false" ]]; then
  echo "[4/5] Running frontend type-check..."
  npm --prefix "${REPO_ROOT}/src/frontend" run check
else
  echo "[4/5] Skipping frontend type-check (--skip-checks)."
fi

echo "[5/5] Starting backend microservices with Docker Compose..."
docker compose up -d --build --wait

echo ""
echo "Backend Gateway is healthy at: https://localhost:8443/health"
echo "Starting standalone frontend server over HTTPS at: https://localhost:4173"
echo "(Press Ctrl+C to stop the frontend server; backend containers keep running until 'make down')"
echo ""

if [[ "${MODE}" == "preview" ]]; then
  npm --prefix "${REPO_ROOT}/src/frontend" run build
  exec npm --prefix "${REPO_ROOT}/src/frontend" run preview
else
  exec npm --prefix "${REPO_ROOT}/src/frontend" run dev
fi

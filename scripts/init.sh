#!/usr/bin/env bash
# Initialize local development environment for Monster Tamers (MESA Group).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

for cmd in uv npm; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "ERROR: '${cmd}' is required but not found on PATH." >&2
    exit 1
  fi
done

echo "[1/5] Creating Python 3.12 virtual environment with uv..."
uv venv --clear --python 3.12 "${REPO_ROOT}/.venv"

echo "[2/5] Installing Python backend and dev dependencies (requirements-dev.txt)..."
uv pip install --python "${REPO_ROOT}/.venv/bin/python" -r requirements-dev.txt

if [[ -d "${REPO_ROOT}/.githooks" ]]; then
  echo "[3/5] Enabling repo git pre-commit hooks (.githooks)..."
  git config core.hooksPath .githooks
else
  echo "[3/5] Skipping git hooks (.githooks directory not found)."
fi

echo "[4/5] Installing Bruno CLI (@usebruno/cli) and frontend npm packages..."
npm install --no-save --no-audit --no-fund @usebruno/cli
if [[ -f "${REPO_ROOT}/src/frontend/package-lock.json" ]]; then
  npm --prefix "${REPO_ROOT}/src/frontend" ci --no-audit --no-fund
else
  npm --prefix "${REPO_ROOT}/src/frontend" install --no-audit --no-fund
fi

echo "[5/5] Ensuring local TLS certificates and backend secrets (./secrets/)..."
"${REPO_ROOT}/scripts/generate_secrets.sh"

echo ""
echo "Initialization complete!"
echo "  - Activate Python venv: source .venv/bin/activate"
echo "  - Start backend stack:  docker compose up --build -d --wait"
echo "  - Run tests:            ./scripts/run_tests.sh pipeline"

#!/usr/bin/env bash
# Clean generated artifacts (venv, caches, node_modules, secrets) after confirmation.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

echo "The following generated files and directories will be removed:"
echo "  - .venv/, .pytest_cache/, .ruff_cache/, and all __pycache__ / *.pyc files"
echo "  - node_modules/ (Bruno CLI), src/frontend/node_modules/, src/frontend/.svelte-kit/, build/, dist/"
echo "  - secrets/* (keeping secrets/.gitkeep)"
echo "  - Local *.db, *.db-wal, *.db-shm files"
echo ""

read -r -p "Proceed with deleting generated files? [y/N]: " confirm_files
if [[ ! "${confirm_files}" =~ ^[Yy]$ ]]; then
  echo "Aborted. No files were deleted."
  exit 0
fi

echo "[clean] Removing Python virtual environment and caches..."
rm -rf "${REPO_ROOT}/.venv" "${REPO_ROOT}/.pytest_cache" "${REPO_ROOT}/.ruff_cache"
find "${REPO_ROOT}" -type d -name "__pycache__" -prune -exec rm -rf {} +
find "${REPO_ROOT}" -type f \( -name "*.pyc" -o -name "*.pyo" \) -delete

echo "[clean] Removing npm dependencies and frontend build artifacts..."
rm -rf \
  "${REPO_ROOT}/node_modules" \
  "${REPO_ROOT}/src/frontend/node_modules" \
  "${REPO_ROOT}/src/frontend/.svelte-kit" \
  "${REPO_ROOT}/src/frontend/build" \
  "${REPO_ROOT}/src/frontend/dist"

echo "[clean] Removing generated secrets (preserving secrets/.gitkeep)..."
if [[ -d "${REPO_ROOT}/secrets" ]]; then
  find "${REPO_ROOT}/secrets" -mindepth 1 ! -name ".gitkeep" -delete
fi

echo "[clean] Removing local SQLite database files..."
find "${REPO_ROOT}" -maxdepth 5 -type f \( -name "*.db" -o -name "*.db-wal" -o -name "*.db-shm" \) -delete

if command -v docker >/dev/null 2>&1 && [[ -f "${REPO_ROOT}/compose.yaml" ]]; then
  echo ""
  read -r -p "Also stop Docker Compose containers and delete DB volumes (docker compose down -v)? [y/N]: " confirm_docker
  if [[ "${confirm_docker}" =~ ^[Yy]$ ]]; then
    echo "[clean] Stopping containers and removing Docker Compose volumes..."
    docker compose down -v --remove-orphans
  else
    echo "[clean] Skipping Docker Compose containers and volumes."
  fi
fi

echo "[clean] Done."

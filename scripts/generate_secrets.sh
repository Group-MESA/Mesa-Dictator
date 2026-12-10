#!/usr/bin/env bash
set -euo pipefail

# Run the secret generator from the repo root so relative paths resolve properly.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

exec uv run python "${SCRIPT_DIR}/generate_secrets.py" "$@"

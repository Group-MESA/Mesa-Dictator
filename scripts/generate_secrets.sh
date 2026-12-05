#!/usr/bin/env bash
set -euo pipefail

# Resolve the directory containing this script and the repository root above it.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Switch to the repository root so uv detects .venv and relative secrets/ resolves cleanly.
cd "${REPO_ROOT}"

# Execute the Python secret generator with all forwarded CLI arguments.
exec uv run python "${SCRIPT_DIR}/generate_secrets.py" "$@"

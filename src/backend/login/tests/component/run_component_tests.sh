#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../../../.." && pwd)"

cd "${REPO_ROOT}"
if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  exec uv run python "${SCRIPT_DIR}/run_component_tests.py" "$@"
fi
exec uv run --isolated --python 3.12 \
  --with-requirements src/backend/login/requirements.txt \
  --with-requirements src/backend/registration/requirements.txt \
  python "${SCRIPT_DIR}/run_component_tests.py" "$@"

#!/usr/bin/env bash
# Monster Tamers (Gruppo MESA) — Unified Test & Pipeline Runner
# Run tests for a single service/component or execute the full CI pipeline locally.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

ALL_SERVICES=(gateway registration login cards_team duels logger)
COMPONENT_SERVICES=(registration login cards_team duels logger)

# Resolve Python and Ruff binaries from the repo-local uv venv when available.
if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  PYTHON_CMD=("${REPO_ROOT}/.venv/bin/python")
else
  PYTHON_CMD=(uv run python)
fi

if [[ -x "${REPO_ROOT}/.venv/bin/ruff" ]]; then
  RUFF_CMD=("${REPO_ROOT}/.venv/bin/ruff")
elif command -v uv >/dev/null 2>&1; then
  RUFF_CMD=(uv run ruff)
else
  RUFF_CMD=(ruff)
fi

usage() {
  cat <<'EOF'
Usage: ./scripts/run_tests.sh <command> [target] [extra args...]

Commands:
  unit [service|all]         Run pytest unit tests for one service or all services + system tests.
                             Services: gateway, registration, login, cards_team, duels, logger
  component [service|all]    Run Bruno component tests for one internal service or all 5 internal services.
                             Services: registration, login, cards_team, duels, logger
  service <service>          Run unit tests + component tests (when available) for a single service.
  system [pytest args...]    Run root system pytest tests (tests/system).
  integration [bru args...]  Run root Bruno integration suite against Gateway (tests/integration).
  lint                       Run Ruff lint (ruff check .) and formatting (ruff format --check .).
  security [service|all]     Run Bandit and pip-audit for one service or all backend services.
  pipeline [flags]           Run the full CI pipeline in order:
                               1) Code quality (ruff) + unit & system tests
                               2) Security checks (bandit + pip-audit)
                             Optional flags:
                               --with-components   Also execute all 5 Bruno component suites
                               --with-integration  Also execute the Bruno integration suite

Examples:
  ./scripts/run_tests.sh unit duels
  ./scripts/run_tests.sh component cards_team
  ./scripts/run_tests.sh service registration
  ./scripts/run_tests.sh integration
  ./scripts/run_tests.sh security gateway
  ./scripts/run_tests.sh pipeline
EOF
}

is_valid_service() {
  local target="$1"
  for svc in "${ALL_SERVICES[@]}"; do
    if [[ "${svc}" == "${target}" ]]; then
      return 0
    fi
  done
  return 1
}

is_component_service() {
  local target="$1"
  for svc in "${COMPONENT_SERVICES[@]}"; do
    if [[ "${svc}" == "${target}" ]]; then
      return 0
    fi
  done
  return 1
}

run_lint() {
  echo "=== [lint] Running ruff check ==="
  "${RUFF_CMD[@]}" check .
  echo "=== [lint] Running ruff format --check ==="
  "${RUFF_CMD[@]}" format --check .
}

run_unit() {
  local target="${1:-all}"
  if [[ $# -gt 0 ]]; then
    shift
  fi

  if [[ "${target}" == "all" ]]; then
    echo "=== [unit] Running all service unit tests + system tests ==="
    "${PYTHON_CMD[@]}" -m pytest "$@"
    return 0
  fi

  if ! is_valid_service "${target}"; then
    echo "ERROR: unknown service '${target}'. Valid services: ${ALL_SERVICES[*]}" >&2
    exit 2
  fi

  echo "=== [unit] Running unit tests for '${target}' ==="
  "${PYTHON_CMD[@]}" -m pytest "src/backend/${target}/tests/unit" "$@"
}

run_component_one() {
  local svc="$1"
  shift
  local comp_dir="${REPO_ROOT}/src/backend/${svc}/tests/component"

  echo "=== [component] Running Bruno component tests for '${svc}' ==="
  if [[ -x "${comp_dir}/run_component_tests.sh" ]]; then
    "${comp_dir}/run_component_tests.sh" "$@"
  elif [[ -x "${comp_dir}/run_bruno_logger.sh" ]]; then
    "${comp_dir}/run_bruno_logger.sh" "$@"
  else
    echo "ERROR: no component test runner found in ${comp_dir}" >&2
    exit 1
  fi
}

run_component() {
  local target="${1:-all}"
  if [[ $# -gt 0 ]]; then
    shift
  fi

  if [[ "${target}" == "all" ]]; then
    for svc in "${COMPONENT_SERVICES[@]}"; do
      run_component_one "${svc}" "$@"
    done
    return 0
  fi

  if ! is_component_service "${target}"; then
    echo "ERROR: '${target}' has no isolated component suite. Valid component services: ${COMPONENT_SERVICES[*]}" >&2
    exit 2
  fi

  run_component_one "${target}" "$@"
}

run_service() {
  if [[ $# -lt 1 ]]; then
    echo "ERROR: specify a service name (${ALL_SERVICES[*]})." >&2
    exit 2
  fi
  local svc="$1"
  shift

  if ! is_valid_service "${svc}"; then
    echo "ERROR: unknown service '${svc}'. Valid services: ${ALL_SERVICES[*]}" >&2
    exit 2
  fi

  run_unit "${svc}" "$@"
  if is_component_service "${svc}"; then
    run_component_one "${svc}"
  else
    echo "=== [service] '${svc}' has no isolated component suite (tested end-to-end via 'integration') ==="
  fi
}

run_system() {
  echo "=== [system] Running root system tests (tests/system) ==="
  "${PYTHON_CMD[@]}" -m pytest tests/system "$@"
}

run_integration() {
  echo "=== [integration] Running root Bruno integration suite ==="
  "${REPO_ROOT}/tests/integration/run_integration_tests.sh" "$@"
}

run_security() {
  local target="${1:-all}"

  if [[ "${target}" == "all" ]]; then
    echo "=== [security] Running Bandit on all backend services ==="
    "${PYTHON_CMD[@]}" -m bandit -r src/backend/*/app -ll -ii
    echo "=== [security] Running pip-audit on all pinned service requirements ==="
    for svc in "${ALL_SERVICES[@]}"; do
      local req="src/backend/${svc}/requirements.txt"
      if [[ -f "${req}" ]]; then
        echo "--- Auditing ${req} ---"
        "${PYTHON_CMD[@]}" -m pip_audit -r "${req}"
      fi
    done
    return 0
  fi

  if ! is_valid_service "${target}"; then
    echo "ERROR: unknown service '${target}'. Valid services: ${ALL_SERVICES[*]}" >&2
    exit 2
  fi

  echo "=== [security] Running Bandit on '${target}' ==="
  "${PYTHON_CMD[@]}" -m bandit -r "src/backend/${target}/app" -ll -ii
  local req="src/backend/${target}/requirements.txt"
  if [[ -f "${req}" ]]; then
    echo "=== [security] Running pip-audit on '${req}' ==="
    "${PYTHON_CMD[@]}" -m pip_audit -r "${req}"
  fi
}

run_pipeline() {
  local with_components=false
  local with_integration=false

  for arg in "$@"; do
    case "${arg}" in
      --with-components) with_components=true ;;
      --with-integration) with_integration=true ;;
      *)
        echo "ERROR: unknown pipeline flag '${arg}'." >&2
        exit 2
        ;;
    esac
  done

  echo "============================================================"
  echo "STAGE 1/2: Code Quality (Ruff) & Unit/System Tests"
  echo "============================================================"
  run_lint
  run_unit all

  if [[ "${with_components}" == true ]]; then
    run_component all
  fi
  if [[ "${with_integration}" == true ]]; then
    run_integration
  fi

  echo "============================================================"
  echo "STAGE 2/2: Security Checks (Bandit & pip-audit)"
  echo "============================================================"
  run_security all

  echo "=== Pipeline completed successfully! ==="
}

if [[ $# -lt 1 ]]; then
  usage
  exit 1
fi

COMMAND="$1"
shift

case "${COMMAND}" in
  -h|--help|help) usage ;;
  lint) run_lint "$@" ;;
  unit) run_unit "$@" ;;
  component) run_component "$@" ;;
  service) run_service "$@" ;;
  system) run_system "$@" ;;
  integration) run_integration "$@" ;;
  security) run_security "$@" ;;
  pipeline|all) run_pipeline "$@" ;;
  *)
    echo "ERROR: unknown command '${COMMAND}'." >&2
    usage
    exit 2
    ;;
esac

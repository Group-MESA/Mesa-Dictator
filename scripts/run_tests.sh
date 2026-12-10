#!/usr/bin/env bash
# Monster Tamers (MESA Group) - Unified Test & Pipeline Runner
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
  unit [service|all]         Run pytest unit tests for one service or all services + offline system tests.
                             Services: gateway, registration, login, cards_team, duels, logger
  component [service|all]    Run Bruno component tests for one internal service or all 5 internal services.
                             Services: registration, login, cards_team, duels, logger
  service <service>          Run unit tests + component tests (when available) for a single service.
  system [pytest args...]    Run offline root system tests (tests/system, -m "not live").
  system-live [pytest args]  Run live Docker Compose system E2E tests (tests/system, -m live).
  integration [mode]         Run root integration tests against Gateway (https://localhost:8443):
                               (default)       Both Bruno collection and pytest integration suite
                               --bruno-only    Only Bruno integration collection
                               --pytest-only   Only pytest integration suite
  lint                       Run Ruff lint (ruff check .) and formatting (ruff format --check .).
  security [service|all]     Run Bandit and pip-audit for one service or all backend services.
  trivy [service|fs|all]     Run Trivy vulnerability/secret scan (fs, one Docker image, or fs + all 6 images).
  pipeline [flags]           Run the CI pipeline in order:
                               1) Code quality (ruff) + unit & offline system tests
                               2) Security checks (bandit + pip-audit, plus Trivy with --with-trivy)
                             Optional flags:
                               --with-components   Also execute all 5 Bruno component suites
                               --with-trivy        Also execute Trivy fs + Docker image scans
                               --with-integration  Also execute Bruno + pytest integration suites
                               --with-system-live  Also execute live Docker Compose system E2E tests
                               --with-live         Shorthand for --with-integration --with-system-live

Examples:
  ./scripts/run_tests.sh unit duels
  ./scripts/run_tests.sh component cards_team
  ./scripts/run_tests.sh service registration
  ./scripts/run_tests.sh integration
  ./scripts/run_tests.sh system-live -v
  ./scripts/run_tests.sh security gateway
  ./scripts/run_tests.sh trivy all
  ./scripts/run_tests.sh pipeline --with-trivy --with-live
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
    echo "=== [unit] Running all service unit tests + offline system tests ==="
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
  echo "=== [system] Running offline root system tests (tests/system) ==="
  "${PYTHON_CMD[@]}" -m pytest -m "not live" tests/system "$@"
}

run_system_live() {
  echo "=== [system-live] Running live Docker Compose system E2E tests (tests/system) ==="
  "${PYTHON_CMD[@]}" -m pytest -m live tests/system "$@"
}

run_integration() {
  local mode="both"
  if [[ $# -gt 0 ]]; then
    case "$1" in
      --bruno-only)
        mode="bruno"
        shift
        ;;
      --pytest-only)
        mode="pytest"
        shift
        ;;
    esac
  fi

  if [[ "${mode}" == "bruno" || "${mode}" == "both" ]]; then
    echo "=== [integration] Running root Bruno integration suite ==="
    if [[ "${mode}" == "bruno" ]]; then
      "${REPO_ROOT}/tests/integration/run_integration_tests.sh" "$@"
    else
      "${REPO_ROOT}/tests/integration/run_integration_tests.sh"
    fi
  fi

  if [[ "${mode}" == "pytest" || "${mode}" == "both" ]]; then
    echo "=== [integration] Running root pytest integration suite ==="
    "${PYTHON_CMD[@]}" -m pytest -m live tests/integration "$@"
  fi
}

run_security() {
  local target="${1:-all}"

  if [[ "${target}" == "all" ]]; then
    echo "=== [security] Running Bandit on all backend services ==="
    "${PYTHON_CMD[@]}" -m bandit -r src/backend/*/app -ll -ii
    echo "=== [security] Running pip-audit on requirements-common.txt and all services ==="
    echo "--- Auditing requirements-common.txt ---"
    "${PYTHON_CMD[@]}" -m pip_audit -r requirements-common.txt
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

run_trivy_fs() {
  echo "=== [trivy] Scanning repository filesystem (vulnerabilities & secrets) ==="
  mkdir -p /tmp/trivy-cache
  if command -v trivy >/dev/null 2>&1; then
    trivy fs \
      --scanners vuln,secret \
      --severity HIGH,CRITICAL \
      --ignore-unfixed \
      --skip-dirs "${REPO_ROOT}/.venv" \
      --skip-dirs "${REPO_ROOT}/secrets" \
      --skip-dirs "${REPO_ROOT}/node_modules" \
      --skip-dirs "${REPO_ROOT}/src/frontend/node_modules" \
      --exit-code 1 \
      "${REPO_ROOT}"
  else
    docker run --rm \
      -v "${REPO_ROOT}:/workspace:ro" \
      -v /tmp/trivy-cache:/root/.cache/ \
      aquasec/trivy:latest fs \
      --scanners vuln,secret \
      --severity HIGH,CRITICAL \
      --ignore-unfixed \
      --skip-dirs /workspace/.venv \
      --skip-dirs /workspace/secrets \
      --skip-dirs /workspace/node_modules \
      --skip-dirs /workspace/src/frontend/node_modules \
      --exit-code 1 \
      /workspace
  fi
}

run_trivy_image_one() {
  local svc="$1"
  local img="mesa-${svc}:trivy"
  echo "=== [trivy] Building and scanning image '${img}' ==="
  mkdir -p /tmp/trivy-cache
  docker build -t "${img}" "${REPO_ROOT}/src/backend/${svc}"
  if command -v trivy >/dev/null 2>&1; then
    trivy image \
      --severity HIGH,CRITICAL \
      --ignore-unfixed \
      --exit-code 1 \
      "${img}"
  else
    docker run --rm \
      -v /var/run/docker.sock:/var/run/docker.sock \
      -v /tmp/trivy-cache:/root/.cache/ \
      aquasec/trivy:latest image \
      --severity HIGH,CRITICAL \
      --ignore-unfixed \
      --exit-code 1 \
      "${img}"
  fi
}

run_trivy() {
  local target="${1:-all}"

  if [[ "${target}" == "fs" ]]; then
    run_trivy_fs
    return 0
  fi

  if [[ "${target}" == "all" ]]; then
    run_trivy_fs
    for svc in "${ALL_SERVICES[@]}"; do
      run_trivy_image_one "${svc}"
    done
    return 0
  fi

  if ! is_valid_service "${target}"; then
    echo "ERROR: unknown trivy target '${target}'. Valid targets: fs, all, ${ALL_SERVICES[*]}" >&2
    exit 2
  fi

  run_trivy_image_one "${target}"
}

run_pipeline() {
  local with_components=false
  local with_trivy=false
  local with_integration=false
  local with_system_live=false

  for arg in "$@"; do
    case "${arg}" in
      --with-components) with_components=true ;;
      --with-trivy) with_trivy=true ;;
      --with-integration) with_integration=true ;;
      --with-system-live) with_system_live=true ;;
      --with-live)
        with_integration=true
        with_system_live=true
        ;;
      *)
        echo "ERROR: unknown pipeline flag '${arg}'." >&2
        exit 2
        ;;
    esac
  done

  echo "============================================================"
  echo "STAGE 1: Code Quality (Ruff) & Unit/Offline System Tests"
  echo "============================================================"
  run_lint
  run_unit all

  if [[ "${with_components}" == true ]]; then
    run_component all
  fi

  echo "============================================================"
  echo "STAGE 2: Security Checks (Bandit, pip-audit & Trivy)"
  echo "============================================================"
  run_security all
  if [[ "${with_trivy}" == true ]]; then
    run_trivy all
  fi

  if [[ "${with_integration}" == true || "${with_system_live}" == true ]]; then
    echo "============================================================"
    echo "STAGE 3: Live Integration & System E2E Tests"
    echo "============================================================"
    if [[ "${with_integration}" == true ]]; then
      run_integration
    fi
    if [[ "${with_system_live}" == true ]]; then
      run_system_live
    fi
  fi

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
  system-live) run_system_live "$@" ;;
  integration) run_integration "$@" ;;
  security) run_security "$@" ;;
  trivy) run_trivy "$@" ;;
  pipeline|all) run_pipeline "$@" ;;
  *)
    echo "ERROR: unknown command '${COMMAND}'." >&2
    usage
    exit 2
    ;;
esac

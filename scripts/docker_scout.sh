#!/usr/bin/env bash
set -euo pipefail

# Set docker scout result folder
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"
DOCKER_SCOUT_RESULTS="$REPO_ROOT/report/docker_scout/scout_cves_report.md"

if [[ -f "${DOCKER_SCOUT_RESULTS}" ]]; then
  read -r -p "[Docker Scout]: File already exists, do you want to remove it [y/N]?: " ANSWER
  case "$ANSWER" in
  [yY])
    rm -f "${DOCKER_SCOUT_RESULTS}"
    ;;
  [nN] | "")
    echo "[Docker Scout]: File unchanged"
    exit 0
    ;;
  *)
    echo "[Docker Scout]: '$ANSWER' is not a valid answer"
    exit 1
    ;;
  esac
fi

IMGS=(
  ase-mesa-gateway:latest
  ase-mesa-registration:latest
  ase-mesa-login:latest
  ase-mesa-cards_team:latest
  ase-mesa-duels:latest
  ase-mesa-logger:latest
  mesa-frontend:latest
  redis:8-alpine
  ase-mesa-logger-mongo:latest
)

: >"$DOCKER_SCOUT_RESULTS"

for img in "${IMGS[@]}"; do
  echo "### $img" >>"$DOCKER_SCOUT_RESULTS"
  docker scout cves "$img" --only-vuln-packages --only-severity critical,high,medium --details --format markdown >>"$DOCKER_SCOUT_RESULTS"
done

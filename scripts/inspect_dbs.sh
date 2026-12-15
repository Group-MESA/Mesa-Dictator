#!/usr/bin/env bash
# Read-only live inspector for all Monster Tamers datastores while Compose is running.
# Inspects SQLite databases (?mode=ro), Redis instances (--scan), and MongoDB (non-root user).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

TARGET="all"
LIMIT=10
RAW_MODE=0

usage() {
  cat <<'EOF'
Usage: ./scripts/inspect_dbs.sh [target] [options]

Targets (default: all):
  all                Inspect all SQLite, Redis, and MongoDB datastores + avatars
  sqlite             Inspect all 3 SQLite DBs (registration, cards_team, duels)
  redis              Inspect all 3 Redis instances (registration, login, duels)
  mongo | logger     Inspect logger-mongo (mesa_logs: poll_cursors & events)
  registration       Inspect registration SQLite DB + registration-redis
  cards_team         Inspect cards_team SQLite DB + uploaded avatars directory
  duels              Inspect duels SQLite DB + duels-redis
  login              Inspect login-redis

Options:
  --limit N          Maximum rows/keys/events to print per table or store (default: 10)
  --raw              Do not truncate long encrypted ciphertext values in output
  -h, --help         Show this help message

Examples:
  ./scripts/inspect_dbs.sh
  ./scripts/inspect_dbs.sh mongo --limit 20
  ./scripts/inspect_dbs.sh duels --raw
  ./scripts/inspect_dbs.sh sqlite --limit 5
EOF
}

# Parse positional target and optional flags cleanly.
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --limit)
      if [[ $# -lt 2 || ! "$2" =~ ^[0-9]+$ || "$2" -lt 1 ]]; then
        echo "ERROR: --limit requires a positive integer." >&2
        exit 2
      fi
      LIMIT="$2"
      shift 2
      ;;
    --raw)
      RAW_MODE=1
      shift
      ;;
    -*)
      echo "ERROR: Unknown option '$1'." >&2
      usage >&2
      exit 2
      ;;
    *)
      TARGET="$1"
      shift
      ;;
  esac
done

# Ensure Docker CLI and daemon are reachable before inspecting containers.
if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: 'docker' command not found on PATH." >&2
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "ERROR: Cannot connect to Docker daemon (is Docker running and accessible?)." >&2
  exit 1
fi

is_container_running() {
  local svc="$1"
  local cid
  cid="$(docker compose ps -q "${svc}" 2>/dev/null || true)"
  if [[ -z "${cid}" ]]; then
    return 1
  fi
  [[ "$(docker inspect -f '{{.State.Running}}' "${cid}" 2>/dev/null || echo false)" == "true" ]]
}

# Inspect one SQLite database in strict read-only URI mode to avoid WAL lock contention.
inspect_sqlite() {
  local svc="$1"
  local db_path="$2"

  echo ""
  echo "========================================================================"
  echo "SQLite: ${svc} (${db_path}, read-only)"
  echo "========================================================================"
  if ! is_container_running "${svc}"; then
    echo "[SKIP] Container '${svc}' is not running."
    return 0
  fi

  docker compose exec -T \
    -e INSPECT_DB_PATH="${db_path}" \
    -e INSPECT_LIMIT="${LIMIT}" \
    -e INSPECT_RAW="${RAW_MODE}" \
    "${svc}" python -c '
import base64
import os
import sqlite3

db_path = os.environ["INSPECT_DB_PATH"]
limit = int(os.environ["INSPECT_LIMIT"])
raw_mode = os.environ["INSPECT_RAW"] == "1"

if not os.path.exists(db_path):
    print(f"[EMPTY] Database file does not exist yet: {db_path}")
    raise SystemExit(0)

# Open in strict read-only URI mode and enforce query_only PRAGMA.
conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
conn.execute("PRAGMA query_only = ON;")

def fmt(val):
    if isinstance(val, (bytes, bytearray)):
        encoded = base64.b64encode(bytes(val)).decode("ascii")
        text = f"<bytes:{len(val)} b64:{encoded}>"
    else:
        text = repr(val)
    if not raw_mode and len(text) > 72:
        return text[:69] + "..."
    return text

tables = [
    row[0]
    for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = '\''table'\'' AND name NOT LIKE '\''sqlite_%'\'' ORDER BY name"
    )
]
if not tables:
    print("[EMPTY] No tables created yet.")
    raise SystemExit(0)

for table in tables:
    quoted = "\"" + table.replace("\"", "\"\"") + "\""
    count = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
    cols = [col[1] for col in conn.execute(f"PRAGMA table_info({quoted})")]
    print(f"\n--- Table: {table} (rows={count}) ---")
    print("Columns:", ", ".join(cols))
    if count == 0:
        continue
    rows = conn.execute(f"SELECT * FROM {quoted} LIMIT ?", (limit,)).fetchall()
    for idx, row in enumerate(rows, start=1):
        pairs = ", ".join(f"{col}={fmt(val)}" for col, val in zip(cols, row))
        print(f"  [{idx}] {pairs}")
    if count > len(rows):
        print(f"  ... ({count - len(rows)} more row(s); increase --limit)")
'
}

# Inspect uploaded avatars directory inside cards_team without reading binary image bytes.
inspect_avatars() {
  echo ""
  echo "========================================================================"
  echo "Avatars Volume: cards_team (/app/avatars)"
  echo "========================================================================"
  if ! is_container_running "cards_team"; then
    echo "[SKIP] Container 'cards_team' is not running."
    return 0
  fi

  docker compose exec -T -e INSPECT_LIMIT="${LIMIT}" cards_team python -c '
import os
from pathlib import Path

limit = int(os.environ["INSPECT_LIMIT"])
root = Path("/app/avatars")
if not root.exists():
    print("[EMPTY] /app/avatars does not exist.")
    raise SystemExit(0)

files = sorted([p for p in root.rglob("*") if p.is_file()])
print(f"Total avatar files: {len(files)}")
for p in files[:limit]:
    print(f"  - {p.relative_to(root)} ({p.stat().st_size} bytes)")
if len(files) > limit:
    print(f"  ... ({len(files) - limit} more file(s); increase --limit)")
'
}

# Inspect one Redis container via --scan, DB size, persistence stats, and key previews.
inspect_redis() {
  local svc="$1"

  echo ""
  echo "========================================================================"
  echo "Redis: ${svc}"
  echo "========================================================================"
  if ! is_container_running "${svc}"; then
    echo "[SKIP] Container '${svc}' is not running."
    return 0
  fi

  docker compose exec -T \
    -e INSPECT_LIMIT="${LIMIT}" \
    -e INSPECT_RAW="${RAW_MODE}" \
    "${svc}" sh -c '
dbsize="$(redis-cli DBSIZE | tr -d "\r")"
aof_enabled="$(redis-cli --raw CONFIG GET appendonly | tail -n 1 | tr -d "\r")"
aof_fsync="$(redis-cli --raw CONFIG GET appendfsync | tail -n 1 | tr -d "\r")"
echo "Keys total: ${dbsize} | appendonly=${aof_enabled} | appendfsync=${aof_fsync}"

shown=0
for key in $(redis-cli --scan); do
  shown=$((shown + 1))
  if [ "${shown}" -gt "${INSPECT_LIMIT}" ]; then
    echo "  ... (more keys exist; increase --limit)"
    break
  fi
  ktype="$(redis-cli --raw TYPE "${key}" | tr -d "\r")"
  kttl="$(redis-cli --raw TTL "${key}" | tr -d "\r")"
  case "${ktype}" in
    string)
      val="$(redis-cli --raw GET "${key}" | tr "\n" " ")"
      if [ "${INSPECT_RAW}" -eq 0 ] && [ "${#val}" -gt 72 ]; then
        val="$(printf "%.69s..." "${val}")"
      fi
      echo "  [${shown}] ${key} (type=${ktype}, ttl=${kttl}s) = ${val}"
      ;;
    hash)
      hlen="$(redis-cli --raw HLEN "${key}" | tr -d "\r")"
      echo "  [${shown}] ${key} (type=${ktype}, ttl=${kttl}s, fields=${hlen})"
      ;;
    set)
      slen="$(redis-cli --raw SCARD "${key}" | tr -d "\r")"
      echo "  [${shown}] ${key} (type=${ktype}, ttl=${kttl}s, members=${slen})"
      ;;
    zset)
      zlen="$(redis-cli --raw ZCARD "${key}" | tr -d "\r")"
      echo "  [${shown}] ${key} (type=${ktype}, ttl=${kttl}s, members=${zlen})"
      ;;
    list)
      llen="$(redis-cli --raw LLEN "${key}" | tr -d "\r")"
      echo "  [${shown}] ${key} (type=${ktype}, ttl=${kttl}s, items=${llen})"
      ;;
    *)
      echo "  [${shown}] ${key} (type=${ktype}, ttl=${kttl}s)"
      ;;
  esac
done
'
}

# Inspect logger-mongo using the non-root application credentials injected in backend.env.
inspect_mongo() {
  echo ""
  echo "========================================================================"
  echo "MongoDB: logger-mongo (non-root user via backend.env)"
  echo "========================================================================"
  if ! is_container_running "logger-mongo"; then
    echo "[SKIP] Container 'logger-mongo' is not running."
    return 0
  fi

  local mongo_js
  mongo_js='
    const limit = Number(process.env.INSPECT_LIMIT || 10);
    const rawMode = process.env.INSPECT_RAW === "1";
    const status = db.runCommand({ connectionStatus: 1 }).authInfo.authenticatedUsers;
    print("Authenticated as:", JSON.stringify(status));
    print("Collections:", JSON.stringify(db.getCollectionNames()));
    print("--- poll_cursors (count=" + db.poll_cursors.countDocuments() + ") ---");
    printjson(db.poll_cursors.find({}, { _id: 0 }).sort({ service: 1 }).toArray());
    const evCount = db.events.countDocuments();
    print("--- events (count=" + evCount + ", showing latest " + Math.min(limit, evCount) + ") ---");
    const docs = db.events.find({}, { _id: 0 }).sort({ timestamp: -1, event_id: -1 }).limit(limit).toArray();
    if (!rawMode) {
      for (const d of docs) {
        if (typeof d.message === "string" && d.message.length > 100) {
          d.message = d.message.slice(0, 97) + "...";
        }
      }
    }
    printjson(docs);
  '

  docker compose exec -T \
    -e INSPECT_LIMIT="${LIMIT}" \
    -e INSPECT_RAW="${RAW_MODE}" \
    -e INSPECT_MONGO_JS="${mongo_js}" \
    logger-mongo sh -c '
      exec mongosh --quiet \
        -u "${MONGO_APP_USERNAME}" \
        -p "${MONGO_APP_PASSWORD}" \
        --authenticationDatabase "${MONGO_DB}" \
        "${MONGO_DB}" \
        --eval "${INSPECT_MONGO_JS}"
    '
}

# Dispatch cleanly according to the requested target.
case "${TARGET}" in
  all)
    inspect_sqlite "registration" "/app/db/registration.db"
    inspect_redis "registration-redis"
    inspect_redis "login-redis"
    inspect_sqlite "cards_team" "/app/db/cards_team.db"
    inspect_avatars
    inspect_sqlite "duels" "/app/db/duels.db"
    inspect_redis "duels-redis"
    inspect_mongo
    ;;
  sqlite)
    inspect_sqlite "registration" "/app/db/registration.db"
    inspect_sqlite "cards_team" "/app/db/cards_team.db"
    inspect_sqlite "duels" "/app/db/duels.db"
    ;;
  redis)
    inspect_redis "registration-redis"
    inspect_redis "login-redis"
    inspect_redis "duels-redis"
    ;;
  mongo|logger)
    inspect_mongo
    ;;
  registration)
    inspect_sqlite "registration" "/app/db/registration.db"
    inspect_redis "registration-redis"
    ;;
  login)
    inspect_redis "login-redis"
    ;;
  cards_team)
    inspect_sqlite "cards_team" "/app/db/cards_team.db"
    inspect_avatars
    ;;
  duels)
    inspect_sqlite "duels" "/app/db/duels.db"
    inspect_redis "duels-redis"
    ;;
  *)
    echo "ERROR: Unknown target '${TARGET}'." >&2
    usage >&2
    exit 2
    ;;
esac

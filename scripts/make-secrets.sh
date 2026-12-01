#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT_DIR=$(CDPATH= cd -- "${SCRIPT_DIR}/.." && pwd)
SECRETS_DIR="${ROOT_DIR}/secrets"

mkdir -p "${SECRETS_DIR}"
touch "${SECRETS_DIR}/.gitkeep"

SERVICES="api-gtw auth game-core battle log-service postgres-logs service-stub"

for svc in ${SERVICES}; do
  openssl req -x509 -newkey rsa:2048 -nodes \
    -keyout "${SECRETS_DIR}/${svc}.key" \
    -out "${SECRETS_DIR}/${svc}.crt" \
    -days 365 \
    -subj "/CN=${svc}" \
    -addext "subjectAltName=DNS:${svc},DNS:localhost,IP:127.0.0.1" 2>/dev/null
done

# Trust store condiviso contenente tutti i certificati self-signed
cat "${SECRETS_DIR}"/*.crt > "${SECRETS_DIR}/ca-bundle.pem"

# Coppia RSA 2048-bit per firma e verifica JWT RS256
openssl genpkey -algorithm RSA \
  -out "${SECRETS_DIR}/jwt_private.pem" \
  -pkeyopt rsa_keygen_bits:2048 2>/dev/null
openssl rsa -in "${SECRETS_DIR}/jwt_private.pem" \
  -pubout -out "${SECRETS_DIR}/jwt_public.pem" 2>/dev/null

# Chiave simmetrica URL-safe base64 da 32 byte per Fernet (at-rest DB encryption)
openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n' > "${SECRETS_DIR}/data_key"

# Password casuale per PostgreSQL (log-service)
openssl rand -hex 24 | tr -d '\n' > "${SECRETS_DIR}/postgres_password"

# Permessi leggibili dai container non-root (USER app uid 10001 / USER postgres)
chmod 644 "${SECRETS_DIR}"/*

echo "Secrets generated in ${SECRETS_DIR}"

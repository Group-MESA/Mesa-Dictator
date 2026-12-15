# Provisioning & Secrets Scripts (`scripts/`)

**Owner**: Mario Stabile *(Infrastructure, Secrets & `compose.yaml`)*  
**References**: [GUIDELINE.md](../GUIDELINE.md) · [compose.yaml](../compose.yaml) · [test_generate_secrets.py](../tests/system/test_generate_secrets.py)

This directory contains the scripts to locally generate all cryptographic material and environment variables required by the **Monster Tamers** backend stack. All artifacts are written to `./secrets/` (excluded from Git) and must never be committed.

---

## 1. Files

| File | Role |
| :--- | :--- |
| [generate_secrets.sh](./generate_secrets.sh) | Bash wrapper (`set -euo pipefail`): locates the repository root, enters the project directory to detect `.venv` via `uv`, and invokes `generate_secrets.py` forwarding all CLI arguments. |
| [generate_secrets.py](./generate_secrets.py) | Python implementation (`cryptography`, `secrets`) that generates a self-signed CA, TLS certificates for the 6 microservices, an `RS256` JWT key pair, and `backend.env`. |
| [init.sh](./init.sh) | Sets up the local `.venv` (Python 3.12 via `uv`), installs `requirements-dev.txt`, enables `.githooks`, installs Bruno CLI & frontend npm deps, and generates secrets. |
| [start.sh](./start.sh) | Runs pre-flight checks (Docker, Node, TLS secrets, frontend type-check) and starts both the backend Docker Compose stack and the HTTPS frontend server. |
| [clean.sh](./clean.sh) | Interactively prompts (`y/N`) before removing generated `.venv`, caches, `node_modules`, `secrets/`, local `.db` files, and optionally Docker Compose volumes. |
| [run_tests.sh](./run_tests.sh) | Modular runner to execute tests per individual service/component (`unit`, `component`, `service`, `system`, `integration`, `lint`, `security`) up to the full pipeline (`pipeline`). |

---

## 2. Usage

From the repository root:

```bash
# Initial generation or idempotent verification in ./secrets/
./scripts/generate_secrets.sh

# Forced regeneration of all certificates, keys, and backend.env
./scripts/generate_secrets.sh --force

# Custom output directory (e.g., tests or local staging)
./scripts/generate_secrets.sh --output-dir /custom/path
```

Or by invoking the Python script directly with `uv`:

```bash
uv run python scripts/generate_secrets.py [--output-dir PATH] [--force]
```

### CLI Options

| Flag | Default | Behavior |
| :--- | :--- | :--- |
| `--output-dir` | `secrets` | Destination directory (created automatically if missing, without touching `.gitkeep`). |
| `--force` | `false` | Overwrites CA, certificates, JWT keys, and `backend.env` even if already present. |

---

## 3. Idempotency and Partial Regeneration

Without `--force`, the script preserves existing secrets on disk and only repairs what is missing:

- **CA (`ca.key`, `ca.crt`)**: reused if both files exist; if either is missing or `--force` is active, the CA is regenerated and consequently all service certificates/keys are regenerated.
- **Services (`<service>.key`, `<service>.crt`)**: if both exist and the CA has not changed, they are preserved; if only `.crt` is missing, the certificate is re-signed by the CA while keeping the existing private key.
- **JWT (`jwt_private.pem`, `jwt_public.pem`)**: if both exist, they are preserved; if only `jwt_public.pem` is missing, it is derived from the existing private key so they remain paired.
- **`backend.env`**: preserved if already present; recreated only if missing or with `--force`.

---

## 4. Generated Artifacts (17 Files)

### Certificate Authority and TLS (RSA 2048, SHA-256)

- **`ca.key`, `ca.crt`**: self-signed X.509 v3 root CA (`CN=MESA-Root-CA`, validity `3650` days, `BasicConstraints ca=True`, `KeyUsage key_cert_sign + crl_sign`).
- **`<service>.key`, `<service>.crt`** for each of the 6 services (`gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`):
  - Private keys in unencrypted PKCS#8 PEM format (`65537`, `2048` bits).
  - X.509 v3 server certificates signed by the root CA (validity `365` days, `ExtendedKeyUsage ServerAuth`).
  - **SAN (`SubjectAlternativeName`)**: `DNS:<service>`, `DNS:localhost`, `IP:127.0.0.1`.

### JWT Signing (`RS256`)

- **`jwt_private.pem`**: RSA 2048 private key (PKCS#8 PEM) used by the `login` service to sign `RS256` tokens.
- **`jwt_public.pem`**: corresponding public key (`SubjectPublicKeyInfo` PEM) mounted read-only by services that verify JWTs.

### Environment Variables (`backend.env`)

Unquoted `KEY=VALUE` file loaded by `compose.yaml` via `env_file`:

| Variable | Description |
| :--- | :--- |
| `INTERNAL_SERVICE_TOKEN` | Random shared token (`secrets.token_urlsafe(32)`) to authenticate `/internal/*` routes (`X-Internal-Service-Token`). |
| `PASSWORD_PEPPER` | Shared cryptographic pepper (`secrets.token_urlsafe(32)`) for Argon2id password hashing. |
| `DB_MASTER_KEY` | 32-byte master key encoded as URL-safe Base64 (`AES-256-GCM` / `HKDF`). |
| `MONGO_INITDB_ROOT_USERNAME` | Initial MongoDB admin user (`mongo_admin`). |
| `MONGO_INITDB_ROOT_PASSWORD` | Random hexadecimal password (`secrets.token_hex(24)`) used by `logger-mongo` bootstrap. |
| `MONGO_APP_USERNAME` | Non-root application user on `mesa_logs` (`logger_user`). |
| `MONGO_APP_PASSWORD` | Random hexadecimal password (`secrets.token_hex(24)`) for `logger_user`. |
| `MONGO_DB` | Dedicated MongoDB database name (`mesa_logs`). |
| `MONGO_URI` | Full URI for `logger` (`mongodb://logger_user:<password>@logger-mongo:27017/mesa_logs?authSource=mesa_logs`). |

---

## 5. Permissions Model and Non-Root Containers (`UID 10001`)

All Python microservices run in containers as `USER appuser` (`UID 10001`). The script applies three permission profiles via `apply_file_permissions`:

| Category | Files | Applied Permissions |
| :--- | :--- | :--- |
| **`public`** | `ca.crt`, `*.crt`, `jwt_public.pem` | `0o644` |
| **`host_private`** | `ca.key`, `backend.env` | `0o600` (not mounted as key files in application containers) |
| **`container_private`** | `*.key` of the 6 services, `jwt_private.pem` | First `0o600`, then read-only ACL `setfacl -m u:10001:r`. If `setfacl` is missing from `PATH` or fails on the current filesystem, it automatically falls back to `0o644` with a warning on stdout so `UID 10001` containers can read `:ro`-mounted files. |

---

## 6. Verification

```bash
# Dedicated system tests (temporary execution in tmp_path, no impact on ./secrets/)
./scripts/run_tests.sh system -v

# Static security scan on the scripts
uv run --with bandit==1.9.4 bandit -r scripts -ll -ii
```

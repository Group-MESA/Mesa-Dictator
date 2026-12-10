# Quick Start Guide — Monster Tamers (MESA Group)

This guide explains how to initialize the environment, start the backend microservices with Docker Compose, and launch the standalone SvelteKit 5 web interface over HTTPS.

---

## 1. Prerequisites

- **Docker** and **Docker Compose v2** (`docker compose`)
- **Node.js 22+** and **npm** (for the standalone frontend)
- **uv** (for the local Python virtual environment and tests)

### First-Time Initialization

From the repository root:

```bash
make init
# or directly: ./scripts/init.sh
```

This script:
- creates `.venv` (Python 3.12) and installs development dependencies;
- configures git hooks (`.githooks/pre-commit`);
- installs frontend npm packages (`src/frontend/node_modules`) and Bruno CLI;
- generates secrets and self-signed TLS certificates in `secrets/` (`scripts/generate_secrets.sh`).

### Quick One-Command Start (Checks + Backend + Frontend)

```bash
make start
# or directly: ./scripts/start.sh
```

This runs pre-flight checks, starts the Docker Compose backend stack, waits for the Gateway to become healthy, and launches the HTTPS frontend at `https://localhost:4173`. Use `make start-preview` to serve the production preview build instead.

---

## 2. Starting the Backend Services (Docker Compose)

From the repository root, start all microservices (`gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`) and their datastores:

```bash
docker compose up -d --build
```

Verify that all containers are up and `healthy`:

```bash
docker compose ps
```

The single public entry point (API Gateway) is exposed at **`https://localhost:8443`**.

To stop the containers while preserving database data in Docker volumes:

```bash
docker compose down
```

To stop everything and **reset** all databases (Docker volumes):

```bash
docker compose down -v
```

---

## 3. Starting the Web Interface Server (Standalone Frontend)

The frontend is a standalone application (outside the Docker Compose backend network) that communicates exclusively with the Gateway at `https://localhost:8443/api/v1`.

### Option A — Development Mode (`vite dev` over HTTPS)

```bash
cd src/frontend
npm run dev
```

The web server starts automatically over **HTTPS** on port **`4173`** (`https://localhost:4173`), using the generated certificates in `secrets/gateway.crt` and `secrets/gateway.key`.

### Option B — Production Preview Mode (`vite preview` over HTTPS)

```bash
cd src/frontend
npm run build
npm run preview
```

`npm run preview` also serves the interface at **`https://localhost:4173`**.

### Option C — Standalone Frontend Docker Container

```bash
docker build -t mesa-frontend ./src/frontend
docker run --rm -p 4173:4173 mesa-frontend
```

---

## 4. First Browser Access (Self-Signed TLS Certificates)

Because both the Gateway (`https://localhost:8443`) and the local frontend (`https://localhost:4173`) use self-signed TLS certificates issued by the local CA:

1. Open **`https://localhost:8443/health`** in your browser and accept the certificate (*Advanced → Proceed to localhost*) until you see `{"status":"ok","service":"gateway"}`.
2. Open **`https://localhost:4173`** in your browser and accept the certificate.

*(Alternatively, import `secrets/ca.crt` into your browser's Trusted Root Certification Authorities to avoid TLS warnings altogether).*

---

## 5. Frontend Checks & Tests

To run type-checking, unit tests (Vitest), and the production build:

```bash
cd src/frontend
npm run check
npm test
npm run build
```

# Guida Rapida all'Avvio — Monster Tamers (Gruppo MESA)

Questa guida spiega come inizializzare l'ambiente, avviare i microservizi backend con Docker Compose e lanciare il server dell'interfaccia web SvelteKit 5 in HTTPS.

---

## 1. Prerequisiti

- **Docker** e **Docker Compose v2** (`docker compose`)
- **Node.js 22+** e **npm** (per il frontend standalone)
- **uv** (per l'ambiente virtuale Python locale e i test)

### Inizializzazione (solo la prima volta)

Dalla root del repository:

```bash
./init.sh
```

Lo script si occupa di:
- creare `.venv` (Python 3.12) e installare le dipendenze di sviluppo;
- configurare i git hooks (`.githooks/pre-commit`);
- installare i pacchetti npm del frontend (`src/frontend/node_modules`) e Bruno CLI;
- generare i segreti e i certificati TLS self-signed in `secrets/` (`scripts/generate_secrets.sh`).

---

## 2. Avvio dei Servizi Backend (Docker Compose)

Dalla root del repository, avvia tutti i microservizi (`gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`) e i rispettivi datastore:

```bash
docker compose up -d --build
```

Verifica che tutti i container siano attivi e `healthy`:

```bash
docker compose ps
```

Il punto di ingresso unico (API Gateway) sarà esposto su **`https://localhost:8443`**.

Per fermare i container mantenendo i database salvati nei volumi Docker:

```bash
docker compose down
```

Per fermare tutto e **azzerare** anche i database (volumi Docker):

```bash
docker compose down -v
```

---

## 3. Avvio del Server dell'Interfaccia Web (Frontend Standalone)

Il frontend è un'applicazione standalone (esterna alla rete Docker Compose) che comunica esclusivamente con il Gateway su `https://localhost:8443/api/v1`.

### Opzione A — Modalità Sviluppo (`vite dev` in HTTPS)

```bash
cd src/frontend
npm run dev
```

Il server web si avvia automaticamente in **HTTPS** sulla porta **`4173`** (`https://localhost:4173`), utilizzando i certificati generati in `secrets/gateway.crt` e `secrets/gateway.key`.

### Opzione B — Modalità Produzione (`vite preview` in HTTPS)

```bash
cd src/frontend
npm run build
npm run preview
```

Anche `npm run preview` espone l'interfaccia su **`https://localhost:4173`**.

### Opzione C — Container Docker Standalone del Frontend

```bash
docker build -t mesa-frontend ./src/frontend
docker run --rm -p 4173:4173 mesa-frontend
```

---

## 4. Primo Accesso nel Browser (Certificati TLS Self-Signed)

Poiché sia il Gateway (`https://localhost:8443`) sia il frontend locale (`https://localhost:4173`) usano certificati TLS self-signed firmati dalla CA locale:

1. Apri **`https://localhost:8443/health`** nel browser e accetta il certificato (*Avanzate → Procedi su localhost*) finché non vedi `{"status":"ok","service":"gateway"}`.
2. Apri **`https://localhost:4173`** nel browser e accetta il certificato.

*(In alternativa, importa il file `secrets/ca.crt` tra le Autorità di certificazione attendibili del tuo browser per evitare qualsiasi avviso TLS).*

---

## 5. Verifica Rapida e Test Frontend

Per eseguire type-check, test unitari (Vitest) e build del frontend:

```bash
cd src/frontend
npm run check
npm test
npm run build
```

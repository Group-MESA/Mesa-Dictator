# Logger Service (`src/backend/logger`)

**Owner**: Mario Stabile *(anche owner di Infrastruttura, Segreti & `compose.yaml`)*  
**Porta interna HTTPS**: `8005`  
**Datastore dedicato**: MongoDB (`mesa_logs`, collections `events` e `poll_cursors`)  
**Riferimenti**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/logger.yaml](../../../docs/openapi/logger.yaml) · [TODO.md](./TODO.md)

---

## 1. Architettura & Struttura Moduli

Il servizio adotta un'architettura **pull-based** per preservare il DAG aciclico del backend: nessuno degli altri microservizi effettua push verso `logger`, né il `gateway` espone proxy verso `logger`.

```text
src/backend/logger/
├── Dockerfile                # python:3.12.8-slim, USER appuser (UID/GID 10001), HTTPS :8005
├── requirements.txt          # Versioni == pinnate da requirements-common.txt
├── README.md
├── TODO.md
├── db/
│   ├── README.md             # Documentazione bootstrap utente MongoDB non-root
│   └── init-logger-user.sh   # Script /docker-entrypoint-initdb.d/ per utente readWrite su mesa_logs
└── app/
    ├── __init__.py
    ├── config.py             # Caricamento fail-fast env e parsing POLL_TARGETS via match/case
    ├── schemas.py            # Modelli Pydantic v2 (extra="forbid", ErrorResponse, LogEvent, HealthResponse)
    ├── sanitizer.py          # Sanitizzazione ricorsiva chiavi sensibili, redazione Bearer/JWT, chiavi MongoDB
    ├── security.py           # Verifica X-Internal-Service-Token (hmac.compare_digest) e JWT RS256
    ├── repository.py         # LogRepositoryProtocol + MongoLogRepository (Motor, bulk upsert idempotente)
    ├── poller.py             # Scheduler periodico async HTTPS con asyncio.Lock e resilienza per target
    ├── routes.py             # Endpoint REST: GET /health, GET /logs, POST /logs/poll-now
    └── main.py               # Factory create_app, lifespan, middleware X-Request-ID/security headers, error handler
```

---

## 2. Configurazione (Variabili d'Ambiente)

Il caricamento avviene in `app/config.py` all'interno del `lifespan` FastAPI (fail-fast se mancanti o malformate):

| Variabile | Obbligatoria | Default | Descrizione |
| :--- | :---: | :--- | :--- |
| `MONGO_URI` | Sì | — | URI di connessione MongoDB con credenziali non-root. |
| `CA_CERT_PATH` | Sì | — | Percorso del certificato CA usato per verificare TLS verso i target. |
| `JWT_PUBLIC_KEY_PATH` | Sì | — | Percorso della chiave pubblica `RS256` (`jwt_public.pem`). |
| `INTERNAL_SERVICE_TOKEN` | Sì | — | Token condiviso per autenticare `X-Internal-Service-Token`. |
| `TLS_CERT_PATH` | Container | `/app/secrets/logger.crt` | Certificato TLS server passato a Uvicorn nel `Dockerfile`. |
| `TLS_KEY_PATH` | Container | `/app/secrets/logger.key` | Chiave privata TLS passata a Uvicorn nel `Dockerfile`. |
| `MONGO_DB` | No | `mesa_logs` | Nome database MongoDB. |
| `POLL_INTERVAL_SECONDS` | No | `5.0` | Intervallo del polling periodico (`> 0`). |
| `POLL_BATCH_LIMIT` | No | `200` | Parametro `limit` inviato ai target (`1..500`). |
| `POLL_TIMEOUT_SECONDS` | No | `3.0` | Timeout HTTP per singolo target (`> 0`). |
| `POLL_TARGETS` | No | 5 target canonici HTTPS | Oggetto JSON o lista CSV `servizio=https://host:port`. |
| `ENABLE_BACKGROUND_POLLER` | No | `true` | Abilita/disabilita il loop automatico allo startup. |

---

## 3. Contratto Eventi Atteso da `GET /internal/logs`

Il `LogPoller` interroga `GET https://<target>/internal/logs?since_id=<cursor>&limit=<batch_limit>` con header `X-Internal-Service-Token` e si aspetta un JSON:

```json
{
  "next_cursor": 42,
  "events": [
    {
      "event_id": 42,
      "timestamp": "2026-12-04T12:00:00Z",
      "event_type": "USER_LOGIN",
      "level": "INFO",
      "user_id": "11111111-1111-1111-1111-111111111111",
      "request_id": "req-uuid",
      "message": "Login riuscito",
      "metadata": { "ip": "127.0.0.1" }
    }
  ]
}
```

- **Campi obbligatori per singolo evento**: `event_id` (`int >= 0`, booleani rifiutati), `timestamp` (ISO-8601), `event_type` (`str` non vuota).
- **Campi opzionali**: `level` (default `"INFO"`), `user_id`, `request_id`, `message`, `metadata` (eventuali chiavi extra vengono sanitizzate e inserite in `metadata`).
- **Sicurezza**: il campo `service` viene sempre imposto dal nome del target configurato (mai dal payload ricevuto); le chiavi sensibili (`password`, `token`, `access_token`, `authorization`, `secret`, `dek`, `kek`, `wrapped_dek`, `pepper`, ecc.) vengono mascherate con `"***"`, i token `Bearer`/JWT nei testi vengono oscurati e le chiavi `$`/`.` vengono neutralizzate prima del salvataggio su MongoDB.

---

## 4. Verifica Locale & Component Test

```bash
# Unit test Python (87 test isolati in tests/unit/logger)
uv run --with pytest==9.2.0 pytest tests/unit/logger -v

# Analisi statica Bandit e audit dipendenze
uv run --with bandit==1.9.4 bandit -r src/backend/logger/app -ll -ii
uv run --with pip-audit==2.10.1 pip-audit -r src/backend/logger/requirements.txt

# Build immagine Docker isolata (non-root appuser)
docker build -t mesa-logger-dev ./src/backend/logger
docker inspect --format '{{.Config.User}}' mesa-logger-dev
```

Per eseguire i component test Bruno in isolamento con lo stub HTTPS, vedi [tests/bruno/components/logger/README.md](../../../tests/bruno/components/logger/README.md).

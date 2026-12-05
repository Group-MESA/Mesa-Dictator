# WARNING — Incompatibilità Runtime `fastapi==0.165.1` + `opentelemetry-api==1.46.0`

> [!CAUTION]
> **LETTURA OBBLIGATORIA PER TUTTI I MEMBRI DEL TEAM E PER TUTTI GLI ASSISTENTI AI**  
> Questo problema impatta **tutti e 6 i microservizi backend** (`gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`) che usano lo stack bloccato in [`requirements-common.txt`](./requirements-common.txt).

---

## 1. Sintomo (Errore Esatto)

Istanziando `FastAPI()` con i parametri di default nello stack bloccato del progetto (`fastapi==0.165.1`), **ogni singola richiesta HTTP** (sia via `TestClient` nei test unitari, sia via `uvicorn` in runtime/Docker) va in crash **prima ancora di raggiungere gli endpoint applicativi** dentro il middleware ASGI nativo di FastAPI (`fastapi/telemetry/_asgi.py:332`):

```text
File ".../fastapi/applications.py", line 1229, in __call__
    await self._native_telemetry(...)
File ".../fastapi/telemetry/_asgi.py", line 332, in __call__
    logger=_logs.get_logger(
           ^^^^^^^^^^^^^^^^^
TypeError: get_logger() takes 1 positional argument but 3 positional arguments (and 1 keyword-only argument) were given
```

---

## 2. Causa Tecnica

1. `fastapi==0.165.1` (versione bloccata in [`requirements-common.txt`](./requirements-common.txt) e [`GUIDELINE.md`](./GUIDELINE.md)) dichiara `opentelemetry-api` come dipendenza diretta **senza limite superiore di versione**.
2. Quando `uv` o `pip` installano le dipendenze (in locale, in GitHub Actions CI o durante `docker build`), risolvono automaticamente **`opentelemetry-api==1.46.0`**.
3. In `opentelemetry-api==1.46.0`, il modulo `opentelemetry._logs` è stato deprecato e rediretto a `opentelemetry.logs`:
   - il `LoggerProvider` restituito di default non viene più classificato come `_unconfigured` da FastAPI (`fastapi/telemetry/_asgi.py:254-258`), attivando quindi il logging telemetrico nativo su ogni richiesta;
   - la firma di `get_logger()` è cambiata e accetta **1 solo argomento posizionale**, mentre `fastapi==0.165.1` continua a invocarla con **3 argomenti posizionali** (`_logs.get_logger("fastapi", __version__, config["logger_provider"], schema_url=_SCHEMA_URL)`).

---

## 3. Soluzione Obbligatoria da Applicare in Tutti i Microservizi

Per risolvere il crash **senza modificare le versioni bloccate** di [`requirements-common.txt`](./requirements-common.txt), ogni microservizio backend deve disabilitare esplicitamente la telemetria OpenTelemetry nativa di FastAPI al momento dell'istanziazione di `FastAPI(...)` in `src/backend/<service>/app/main.py`:

```python
from fastapi import FastAPI

app = FastAPI(
    title="Monster Tamers - <Service Name>",
    version="1.0.0",
    lifespan=lifespan,
    # Disabilita il middleware OpenTelemetry nativo di FastAPI 0.165:
    # 1) MESA usa il proprio servizio `logger` pull-based (GET /internal/logs);
    # 2) Evita TypeError in fastapi==0.165.1 con opentelemetry-api==1.46.0.
    telemetry={"tracing": False, "metrics": False, "logs": False},
)
```

### Perché questa è la soluzione adottata nel progetto
- Mantiene **intatte** tutte le versioni pin-nate (`==`) di [`requirements-common.txt`](./requirements-common.txt) e [`GUIDELINE.md`](./GUIDELINE.md).
- È pienamente coerente con l'architettura del **Gruppo MESA**: il progetto utilizza il proprio microservizio dedicato `logger` (`:8005`, architettura pull su `GET /internal/logs`), evitando overhead inutile di tracing/metrics/logs OpenTelemetry.
- È già stata applicata e verificata con successo sul microservizio `gateway` (`70/70` test `pytest` verdi, `0` issue `bandit`, `0` CVE `pip-audit`).

---

## 4. Come Riprodurre il Problema e Verificare la Fix (in 5 secondi con `uv`)

Chiunque nel team può verificare il bug e la soluzione senza creare ambienti permanenti:

### A) Riproduzione del crash (`FastAPI()` di default)
```bash
uv run --isolated --python 3.12 --with fastapi==0.165.1 --with httpx==0.29.0 python -c '
from fastapi import FastAPI
from fastapi.testclient import TestClient

app = FastAPI()

@app.get("/health")
def health():
    return {"status": "ok"}

with TestClient(app) as client:
    print(client.get("/health").json())
'
```
**Output atteso**: crash con `TypeError: get_logger() takes 1 positional argument but 3 positional arguments (and 1 keyword-only argument) were given`.

### B) Verifica della fix (`telemetry={"tracing": False, "metrics": False, "logs": False}`)
```bash
uv run --isolated --python 3.12 --with fastapi==0.165.1 --with httpx==0.29.0 python -c '
from fastapi import FastAPI
from fastapi.testclient import TestClient

app = FastAPI(telemetry={"tracing": False, "metrics": False, "logs": False})

@app.get("/health")
def health():
    return {"status": "ok"}

with TestClient(app) as client:
    print(client.get("/health").json())
'
```
**Output atteso**: `{'status': 'ok'}`.

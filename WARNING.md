# WARNING — Runtime Incompatibility `fastapi==0.165.1` + `opentelemetry-api==1.46.0`

> [!CAUTION]
> **MANDATORY READING FOR ALL TEAM MEMBERS AND ALL AI ASSISTANTS**  
> This issue affects **all 6 backend microservices** (`gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`) using the pinned stack in [`requirements-common.txt`](./requirements-common.txt).

---

## 1. Symptom (Exact Error)

When instantiating `FastAPI()` with default parameters in the project's pinned stack (`fastapi==0.165.1`), **every single HTTP request** (both via `TestClient` in unit tests and via `uvicorn` at runtime/Docker) crashes **before reaching any application endpoint** inside FastAPI's native ASGI telemetry middleware (`fastapi/telemetry/_asgi.py:332`):

```text
File ".../fastapi/applications.py", line 1229, in __call__
    await self._native_telemetry(...)
File ".../fastapi/telemetry/_asgi.py", line 332, in __call__
    logger=_logs.get_logger(
           ^^^^^^^^^^^^^^^^^
TypeError: get_logger() takes 1 positional argument but 3 positional arguments (and 1 keyword-only argument) were given
```

---

## 2. Technical Root Cause

1. `fastapi==0.165.1` (pinned in [`requirements-common.txt`](./requirements-common.txt) and [`GUIDELINE.md`](./GUIDELINE.md)) declares `opentelemetry-api` as a direct dependency **without an upper version bound**.
2. When `uv` or `pip` resolves dependencies (locally, in GitHub Actions CI, or during `docker build`), it automatically installs **`opentelemetry-api==1.46.0`**.
3. In `opentelemetry-api==1.46.0`, the `opentelemetry._logs` module was deprecated and redirected to `opentelemetry.logs`:
   - the default `LoggerProvider` returned is no longer classified as `_unconfigured` by FastAPI (`fastapi/telemetry/_asgi.py:254-258`), triggering native telemetry logging on every request;
   - the signature of `get_logger()` changed to accept **only 1 positional argument**, whereas `fastapi==0.165.1` still calls it with **3 positional arguments** (`_logs.get_logger("fastapi", __version__, config["logger_provider"], schema_url=_SCHEMA_URL)`).

---

## 3. Mandatory Fix to Apply Across All Microservices

To resolve the crash **without modifying the pinned versions** in [`requirements-common.txt`](./requirements-common.txt), every backend microservice must explicitly disable FastAPI's native OpenTelemetry telemetry when instantiating `FastAPI(...)` in `src/backend/<service>/app/main.py`:

```python
from fastapi import FastAPI

app = FastAPI(
    title="Monster Tamers - <Service Name>",
    version="1.0.0",
    lifespan=lifespan,
    # Disable FastAPI 0.165 native OpenTelemetry middleware:
    # 1) MESA uses its own pull-based `logger` service (GET /internal/logs);
    # 2) Avoids TypeError in fastapi==0.165.1 with opentelemetry-api==1.46.0.
    telemetry={"tracing": False, "metrics": False, "logs": False},
)
```

### Why This Solution Is Adopted in the Project
- Keeps all pinned (`==`) versions in [`requirements-common.txt`](./requirements-common.txt) and [`GUIDELINE.md`](./GUIDELINE.md) **intact**.
- Fully aligns with **MESA Group's** architecture: the project uses its own dedicated `logger` microservice (`:8005`, pull architecture on `GET /internal/logs`), avoiding unnecessary OpenTelemetry tracing/metrics/logs overhead.
- Already applied and verified successfully on the `gateway` microservice (`70/70` `pytest` tests passing, `0` `bandit` issues, `0` `pip-audit` CVEs).

---

## 4. How to Reproduce the Issue and Verify the Fix (in 5 seconds with `uv`)

Anyone on the team can verify both the bug and the fix without creating permanent environments:

### A) Reproducing the crash (default `FastAPI()`)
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
**Expected output**: crash with `TypeError: get_logger() takes 1 positional argument but 3 positional arguments (and 1 keyword-only argument) were given`.

### B) Verifying the fix (`telemetry={"tracing": False, "metrics": False, "logs": False}`)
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
**Expected output**: `{'status': 'ok'}`.

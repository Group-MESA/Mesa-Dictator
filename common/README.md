# Modulo `common/`

Il package `common/` contiene i componenti condivisi dai 5 microservizi backend (`api-gtw`, `auth`, `game-core`, `battle`, `log-service`), copiato nei rispettivi build context Docker.

## Moduli disponibili

### 1. [`encryption.py`](encryption.py) — Cifratura at-rest con Fernet

Fornisce helper per cifrare e decifrare i dati sensibili salvati nei database dedicati (`auth.db`, `game_core.db`, `battle.db`, `postgres-logs`).

#### Risoluzione della chiave simmetrica
La funzione `load_data_key(key_path=None)` cerca la chiave Fernet in questo ordine:
1. Parametro esplicito `key_path`
2. Variabile d'ambiente `DATA_KEY_PATH`
3. Docker Secret `/run/secrets/data_key`
4. File locale `secrets/data_key`

#### API pubblica
- `DataEncryptionError(ValueError)`: eccezione sollevata in caso di chiave mancante/invalida, token manomesso (`InvalidToken`) o JSON non valido.
- `load_data_key(key_path=None) -> bytes`
- `get_fernet(key_path=None) -> Fernet`
- `encrypt_value(plaintext: str | bytes, key_path=None) -> str`
- `decrypt_value(token: str | bytes, key_path=None) -> str`
- `encrypt_json(payload: Any, key_path=None) -> str` (serializza con `allow_nan=False` prima di cifrare)
- `decrypt_json(token: str | bytes, key_path=None) -> Any`

#### Esempio d'uso nei microservizi stateful
```python
from common.encryption import DataEncryptionError, decrypt_json, encrypt_json, encrypt_value, decrypt_value

encrypted_email = encrypt_value("player@example.com")
email = decrypt_value(encrypted_email)

encrypted_state = encrypt_json({"turn": 3, "hp": 80})
state = decrypt_json(encrypted_state)
```

---

### 2. [`secure.py`](secure.py) — Hardening FastAPI, validazione input e JWT `RS256`

Fornisce la protezione delle app FastAPI, schemi Pydantic strict e la verifica decentralizzata dei token JWT.

#### Hardening dell'app (`harden`)
Applicare `harden(app)` subito dopo `app = FastAPI(...)`:
- **`SecurityHardeningMiddleware`**:
  - Controlla sia l'header `Content-Length` sia i byte letti dallo stream ASGI: se superano `MAX_CONTENT_LENGTH` (`10_000` byte di default), risponde con `413 {"error": "payload_too_large", "message": "..."}`.
  - Se il body non vuoto ha `Content-Type: application/json` (o `+json`), rifiuta le costanti `NaN`, `Infinity` e `-Infinity` o JSON malformato con `400 {"error": "invalid_json", "message": "..."}`.
- **Exception handler uniformi**:
  - Converte i `422` (`RequestValidationError`) di default di FastAPI in `400 {"error": "validation_error", "message": "..."}`.
  - Normalizza tutte le `HTTPException` nel formato `{"error": "<code>", "message": "<text>"}`, preservando gli header (es. `WWW-Authenticate`).

#### Validazione Pydantic e anti log-injection (CWE-117)
- `StrictBaseModel`: estende `BaseModel` con `extra="forbid"` e `allow_inf_nan=False`.
- Tipi strict ri-esportati: `StrictInt`, `StrictFloat`, `StrictBool`, `StrictStr` (es. `StrictInt` rifiuta `True`/`False`).
- `is_clean_text(value, max_length=1_000) -> bool`: verifica che la stringa sia non vuota, non composta da soli spazi (`bool(value.strip())`), entro `max_length` e con soli caratteri stampabili (`value.isprintable()`, bloccando `\n`, `\r`, `\x00`, `\t`).
- `validate_clean_text(value, field_name="value", max_length=1_000) -> str`: solleva `ValueError` se non valida.
- `sanitize_log_text(value, max_length=1_000) -> str`: sostituisce i caratteri non stampabili con spazi e tronca a `max_length`.

#### Verifica JWT `RS256` decentralizzata
`load_jwt_public_key(public_key_path=None)` risolve la chiave pubblica in quest'ordine:
1. Parametro `public_key_path`
2. Variabile d'ambiente `JWT_PUBLIC_KEY_PATH`
3. `/run/secrets/jwt_public` oppure `/run/secrets/jwt_public.pem`
4. `secrets/jwt_public.pem`

`verify_jwt_token(token)` decodifica esclusivamente con algoritmo `RS256`, controllando `iss` (`JWT_ISSUER`, default `mesa-dictator-auth`), `aud` (`JWT_AUDIENCE`, default `mesa-dictator-api`) e la presenza di tutti i claim obbligatori (`iss`, `aud`, `sub`, `iat`, `exp`, `jti`, `roles`).

`require_auth(*allowed_roles)` è la dependency FastAPI da usare sulle rotte protette:
- Restituisce `401` se il Bearer token manca, è scaduto (`token_expired`) o non è valido (`invalid_token`).
- Restituisce `403` se `allowed_roles` è specificato e nessuno dei ruoli dell'utente corrisponde.
- Restituisce i claim decodificati più `"raw_token"` (utile per inoltrare l'header `Authorization` tra microservizi).

#### Esempio d'uso in `main.py` e `schemas.py`
```python
from fastapi import Depends, FastAPI
from pydantic import field_validator
from common.secure import StrictBaseModel, StrictInt, harden, require_auth, validate_clean_text

app = harden(FastAPI())

class TeamInput(StrictBaseModel):
    team_name: str
    slot_count: StrictInt

    @field_validator("team_name")
    @classmethod
    def check_name(cls, value: str) -> str:
        return validate_clean_text(value, field_name="team_name", max_length=64)

@app.post("/team")
def save_team(payload: TeamInput, claims: dict = Depends(require_auth("player"))):
    return {"user_id": claims["sub"], "team_name": payload.team_name}

@app.get("/logs")
def read_logs(claims: dict = Depends(require_auth("admin"))):
    return {"admin": claims["sub"]}
```

---

### 3. [`https_client.py`](https_client.py) — Client HTTPS interno con TLS e Circuit Breaker

Gestisce le chiamate HTTP/HTTPS sincrone tra microservizi (`api-gtw -> *`, `auth -> game-core`, `battle -> game-core`) con verifica TLS esplicita, timeout configurabili e Circuit Breaker per prevenire errori a cascata (*Wobbly service interaction*).

#### Risoluzione del trust store CA e `create_ssl_context`
`resolve_ca_bundle(ca_path=None)` cerca il bundle CA in quest'ordine:
1. Parametro esplicito `ca_path`
2. Variabile d'ambiente `CA_BUNDLE_PATH`
3. `/run/secrets/ca` oppure `/run/secrets/ca-bundle.pem`
4. `secrets/ca-bundle.pem`

`create_ssl_context(ca_path=None) -> ssl.SSLContext` crea il contesto TLS con `ssl.create_default_context(cafile=...)` e converte eventuali `FileNotFoundError` / `OSError` / `ssl.SSLError` in `HTTPException(500, {"error": "tls_configuration_error", ...})`.

#### `CircuitBreaker`
Macchina a 3 stati (`CLOSED`, `OPEN`, `HALF_OPEN`) con valori predefiniti `DEFAULT_FAILURE_THRESHOLD = 3` e `DEFAULT_RECOVERY_TIMEOUT = 15.0` secondi:
- `CLOSED`: consente tutte le richieste; apre il circuito (`OPEN`) dopo `failure_threshold` errori consecutivi (timeout, errori di rete o HTTP `>= 500`).
- `OPEN`: blocca immediatamente le chiamate sollevando `HTTPException(503, {"error": "service_unavailable", ...})` fino allo scadere di `recovery_timeout`.
- `HALF_OPEN`: consente una **sola** richiesta di prova concorrente (le altre richieste simultanee ricevono subito `503 service_unavailable` finché la prova non termina); se ha successo (`< 500`) torna a `CLOSED`, altrimenti riapre su `OPEN`.

#### `ServiceClient`
Avvolge `httpx.AsyncClient` con `verify=create_ssl_context(...)` e `timeout=httpx.Timeout(DEFAULT_TIMEOUT)` (`3.0` secondi di default), esponendo `request`, `get`, `post`, `put`, `patch`, `delete` e gestione `async with` / `aclose()`.
Traduce gli errori verso l'upstream in risposte HTTP uniformi:
- Circuito aperto -> `503 service_unavailable`
- `httpx.TimeoutException` -> `504 upstream_timeout`
- `httpx.HTTPError` o risposta upstream `>= 500` -> `502 bad_gateway`
- Risposte `< 500` (inclusi `2xx` e `4xx`) -> restituite normalmente senza aprire il circuito.

#### Esempio d'uso tra microservizi
```python
from common.https_client import ServiceClient

game_core_client = ServiceClient("https://game-core:5005", service_name="game-core")

async def validate_team(user_id: str, bearer_token: str) -> dict:
    resp = await game_core_client.get(
        f"/internal/teams/{user_id}/validate-for-battle",
        headers={"Authorization": f"Bearer {bearer_token}"},
    )
    return resp.json()
```

---

### 4. [`log_client.py`](log_client.py) — Audit Logging asincrono non bloccante

Invia eventi strutturati a `log-service` (`DEFAULT_LOG_SERVICE_URL = "https://log-service:5005/internal/logs"`, sovrascrivibile con `LOG_SERVICE_URL`, timeout `LOG_TIMEOUT = 2.0`) tramite `FastAPI BackgroundTasks`, senza mai bloccare o far fallire la rotta chiamante.

#### API pubblica
- `build_log_event(*, service, event_type, level="INFO", user_id=None, trace_id=None, payload=None) -> dict`: genera `timestamp` UTC ISO-8601, `trace_id` (`uuid4` se omesso) e sanitizza ricorsivamente stringhe e chiavi con `sanitize_log_text` (anti CWE-117) convertendo eventuali `NaN`/`Infinity`.
- `send_log_event(event, *, log_url=None, ca_path=None, timeout=2.0, transport=None) -> bool`: invia l'evento in `POST` JSON su TLS catturando qualsiasi errore di rete/HTTP e restituendo `True`/`False`.
- `emit_log(background_tasks, *, service, event_type, level="INFO", user_id=None, trace_id=None, payload=None, ...) -> dict`: costruisce l'evento e schedula `send_log_event` su `background_tasks`.

#### Esempio d'uso in una rotta FastAPI
```python
from fastapi import BackgroundTasks, Depends, FastAPI
from common.log_client import emit_log
from common.secure import harden, require_auth

app = harden(FastAPI())

@app.post("/session-check")
def check(background_tasks: BackgroundTasks, claims: dict = Depends(require_auth("player"))):
    emit_log(
        background_tasks,
        service="auth",
        event_type="SESSION_CHECK",
        user_id=claims["sub"],
        payload={"role": claims["roles"][0]},
    )
    return {"status": "ok"}
```

---

## Esecuzione Unit Test (`pytest`)

I test unitari Level 1 del package `common/` sono suddivisi per modulo in `common/tests/`:
- [`tests/conftest.py`](tests/conftest.py): fixture condivise (chiave Fernet, coppie RSA, certificati X.509 self-signed)
- [`tests/test_encryption.py`](tests/test_encryption.py)
- [`tests/test_secure.py`](tests/test_secure.py)
- [`tests/test_https_client.py`](tests/test_https_client.py)
- [`tests/test_log_client.py`](tests/test_log_client.py)

```sh
.venv/bin/pytest common/tests -v
```



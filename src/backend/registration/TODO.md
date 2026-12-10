# TODO — Registration Service (`src/backend/registration`)

**Owner**: Simone Infantino  
**Porta interna HTTPS**: `8001`  
**Datastore dedicati**: `SQLite` (`db/registration.db`) + `Redis` (`registration-redis:6379`)  
**Riferimenti**: [GUIDELINE.md](../../../GUIDELINE.md) · [docs/api-contracts.md](../../../docs/api-contracts.md) · [docs/openapi/registration.yaml](../../../docs/openapi/registration.yaml)

---

## 1. Setup Infrastruttura & Dipendenze
- [x] Creare `requirements.txt` con le versioni bloccate di [requirements-common.txt](../../../requirements-common.txt) (`fastapi==0.165.1`, `uvicorn[standard]==0.55.0`, `pydantic==2.14.4`, `email-validator==2.4.0`, `argon2-cffi==25.1.0`, `cryptography==51.0.0`, `aiosqlite==0.22.1`, `redis==8.2.0`).
- [x] Scrivere `Dockerfile` (`python:3.12.8-slim`, utente non-root `appuser` UID `10001`) con avvio Uvicorn TLS sulla porta `8001`.
- [x] Creare `app/config.py`: caricare `SQLITE_PATH`, `REDIS_URL`, `PASSWORD_PEPPER`, `INTERNAL_SERVICE_TOKEN`, `TLS_CERT_PATH`, `TLS_KEY_PATH`.

## 2. Sicurezza, Hashing & Envelope Encryption per Utente (`app/security.py`)
- [x] **Hashing Password (`Argon2id + Pepper`)**: combinare `password + PEPPER` (o HMAC pre-hash) e generare hash con `argon2.PasswordHasher`.
- [x] **Cifratura Database legata alla password utente (Envelope Encryption)**:
  - Alla registrazione generare un `kdf_salt` (16 byte random) e una `user_dek` (32 byte AES-256 random).
  - Derivare la **KEK** dalla password utente tramite `PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=kdf_salt, iterations=600_000)`.
  - Cifrare (*wrap*) `user_dek` con `AESGCM(kek)` e salvare `(wrapped_dek, dek_nonce, kdf_salt)` nella tabella `users`.
  - Usare `AESGCM(user_dek)` per cifrare i dati sensibili dell'utente (`email_ct`, `email_nonce`, eventuali metadati PII) prima della scrittura su `registration.db`.
  - In fase di verifica login (`verify-credentials`), verificare Argon2id e testare il unwrap della `user_dek` con la password fornita.
- [x] Verificare `X-Internal-Service-Token` con `hmac.compare_digest` su tutti gli endpoint `/internal/*`.

## 3. Bloom Filter & Repository (`app/bloom.py`, `app/repository.py`)
- [x] Implementare un Bloom Filter deterministico (es. `bit_size=8192`, `hash_count=5`, `hashlib.sha256` con salt) serializzabile in `bitset_b64` + `version` incrementale.
- [x] All'avvio (`lifespan`), inizializzare la tabella `users` in `registration.db` (query **solo parametrizzate** `?`) e ricostruire il Bloom Filter in `registration-redis` caricando tutti gli `username` esistenti.
- [x] Ad ogni nuova registrazione andata a buon fine, aggiungere `username` al Bloom Filter e incrementare `bf_version` atomicamente.

## 4. Log Buffer per Pull di `logger` (`app/log_buffer.py`)
- [x] Implementare ring-buffer locale di eventi (`USER_REGISTERED`, `REGISTER_CONFLICT`, `VERIFY_SUCCESS`, `VERIFY_FAILED`, `BF_SNAPSHOT_SERVED`) senza mai includere password, `email`, `user_dek` o `PEPPER`.
- [x] Esporre `GET /internal/logs?since_id=0&limit=200` protetto da `X-Internal-Service-Token`.

## 5. Business Logic & Endpoint REST (`app/schemas.py`, `app/service.py`, `app/routes.py`)
- [x] Modelli Pydantic `extra="forbid"`, regex `username` `^[a-zA-Z0-9_]{3,24}$`, `password` min 8 char, `EmailStr | None`.
- [x] Usare `match ... case` per gestire gli stati di risposta/errori su dizionari e payload JSON.
- [x] Implementare gli endpoint:
  - `GET /health` $\rightarrow$ `200 OK`
  - `POST /register` $\rightarrow$ `201 Created` (`user_id` UUID, `username`, `created_at`), `409 Conflict` se `username` esiste già, `422` se input invalido.
  - `GET /internal/bloom-filter` (`X-Internal-Service-Token`) $\rightarrow$ `200 OK` con `{version, bit_size, hash_count, salt, bitset_b64}`.
  - `POST /internal/verify-credentials` (`X-Internal-Service-Token`) $\rightarrow$ `200 OK` `{valid: true, user_id, username}` oppure `401 Unauthorized` (eseguendo dummy Argon2 verify se utente assente per evitare timing attack).
  - `GET /internal/logs` (`X-Internal-Service-Token`).

## 6. Verifica & Testing
- [x] Unit test in `src/backend/registration/tests/unit/`: Argon2id+pepper, unwrap `user_dek` con password corretta vs errata, cifratura/decifratura `email`, assenza falsi negativi del Bloom Filter.
- [x] Bruno component tests in `src/backend/registration/tests/component/`: almeno un `2xx` e un `4xx` per `/register`, `/internal/bloom-filter`, `/internal/verify-credentials`, `/internal/logs`.
- [x] Esportare OpenAPI e verificare con `./scripts/run_tests.sh service registration` e `./scripts/run_tests.sh security registration`.

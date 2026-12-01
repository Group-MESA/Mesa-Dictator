# Test Unitari di `common/` (`common/tests/`)

Questa cartella contiene la suite di **Level 1 Unit Test** (`pytest`) per i moduli condivisi di [`common/`](../README.md): **50 test case** totali distribuiti su **36 funzioni** di test.

Tutti i test sono isolati ed eseguibili senza container Docker né `secrets/` pre-generati, perché creano chiavi Fernet, coppie RSA 2048-bit e certificati X.509 self-signed effimeri in `tmp_path` tramite le fixture di [`conftest.py`](conftest.py).

## Comandi di esecuzione

Dalla root del repository:

```sh
.venv/bin/pytest common/tests -v
```

Esecuzione compatta o di un singolo modulo:

```sh
.venv/bin/pytest common/tests -q
.venv/bin/pytest common/tests/test_secure.py -v
```

## Struttura dei file

### 1. [`conftest.py`](conftest.py) — Fixture ed helper condivisi
- `temp_data_key`: genera una chiave Fernet temporanea e imposta `DATA_KEY_PATH`.
- `rsa_keypair` / `other_rsa_private_key` (`scope="session"`): generano coppie RSA 2048-bit una sola volta per sessione di test.
- `temp_rsa_keys`: salva la chiave pubblica temporanea e imposta `JWT_PUBLIC_KEY_PATH`.
- `temp_ca_bundle` / `build_self_signed_cert`: generano certificati X.509 self-signed con SAN `localhost` / `127.0.0.1` e impostano `CA_BUNDLE_PATH`.
- `make_jwt`: helper per creare token `RS256` validi o con claim omessi/alterati.

### 2. [`test_encryption.py`](test_encryption.py) — **7 test**
Copre [`common/encryption.py`](../encryption.py):
- Round-trip di cifratura/decifratura per stringhe, `bytes` e JSON.
- Manomissione di un bit reale nel ciphertext decodificato e rifiuto di payload binari non UTF-8 (`DataEncryptionError`).
- Rifiuto di chiavi errate, file mancanti/vuoti/malformati, float `NaN` in `encrypt_json` e JSON corrotto.
- Ordine di risoluzione della chiave `data_key` (`key_path` > `DATA_KEY_PATH` > `/run/secrets/data_key` > path locale).

### 3. [`test_secure.py`](test_secure.py) — **26 test case su 15 funzioni**
Copre [`common/secure.py`](../secure.py):
- Validazione anti log-injection (CWE-117): rifiuto di `\n`, `\r`, `\t`, `\x00`, stringhe di soli spazi (`"   "`) e testi oltre 1000 caratteri; sanitizzazione con `sanitize_log_text`.
- Middleware `harden(app)` e `SecurityHardeningMiddleware`: blocco `413 payload_too_large` (anche su stream chunked senza `Content-Length`), blocco `400 invalid_json` su `NaN` / `-Infinity` / JSON malformato (`application/json`, `charset=utf-8`, `+json`), accettazione stringhe lecite (`"Nancy Infinity"`) e body binari senza `Content-Type`, errori uniformi `{"error", "message"}`, `StrictBaseModel` (`extra="forbid"`, `StrictInt`).
- Verifica JWT `RS256` e `require_auth`: `401` su header assente, token scaduto (`token_expired`), `alg: none`, altra chiave RSA e claim invalidi/mancanti (`aud`, `jti`, `roles` stringa, `sub` vuoto) con controllo di `error` e `WWW-Authenticate: Bearer`; RBAC (`403 forbidden` / `200`); `500 auth_configuration_error` su chiave pubblica mancante; fallback path chiave pubblica.

### 4. [`test_https_client.py`](test_https_client.py) — **12 test case su 9 funzioni**
Copre [`common/https_client.py`](../https_client.py):
- Risoluzione del trust store CA (`ca_path` > `CA_BUNDLE_PATH` > `/run/secrets/ca` > `/run/secrets/ca-bundle.pem` > path locale) e conversione di CA mancanti/corrotte in `500 tls_configuration_error`.
- Handshake TLS reale su socket loopback `127.0.0.1` senza `MockTransport` (`200` con CA valida, `502` con CA errata).
- Traduzione degli errori upstream (`504 upstream_timeout`, `502 bad_gateway`) e propagazione del timeout predefinito (`3.0`s) o per singola richiesta (`1.25`s).
- Macchina a stati `CircuitBreaker`: reset su successo (`fail-fail-ok-fail`), chiusura in `HALF_OPEN` su `2xx`/`4xx`, riapertura su errore e accesso limitato a una sola prova concorrente (`5` richieste simultanee respinte subito con `503 service_unavailable`).

### 5. [`test_log_client.py`](test_log_client.py) — **5 test**
Copre [`common/log_client.py`](../log_client.py):
- Sanitizzazione CWE-117 ricorsiva su chiavi/valori, normalizzazione `NaN`/`Infinity` e conservazione dei tipi scalari (`int`, `bool`, `float`, `None`).
- Troncamento ai limiti massimi (`64`, `16`, `128`, `1000` caratteri).
- Verifica dell'URL target, del metodo `POST` e del body JSON inviato.
- Comportamento non bloccante su errori (`500`, `ConnectError`, CA mancante) e consegna asincrona tramite `FastAPI BackgroundTasks`.

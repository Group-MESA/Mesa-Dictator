# Script di Provisioning & Segreti (`scripts/`)

**Owner**: Mario Stabile *(Infrastruttura, Segreti & `compose.yaml`)*  
**Riferimenti**: [GUIDELINE.md](../GUIDELINE.md) · [compose.yaml](../compose.yaml) · [test_generate_secrets.py](../tests/system/test_generate_secrets.py)

Questa directory contiene gli script per generare in locale tutto il materiale crittografico e le variabili d'ambiente richieste dallo stack backend di **Monster Tamers**. Tutti gli artefatti vengono scritti in `./secrets/` (directory esclusa da Git) e non devono mai essere committati.

---

## 1. File Presenti

| File | Ruolo |
| :--- | :--- |
| [generate_secrets.sh](./generate_secrets.sh) | Wrapper Bash (`set -euo pipefail`): individua la root del repository, entra nella directory di progetto per rilevare `.venv` tramite `uv` e invoca `generate_secrets.py` inoltrando tutti gli argomenti CLI. |
| [generate_secrets.py](./generate_secrets.py) | Implementazione Python (`cryptography`, `secrets`) che genera CA self-signed, certificati TLS dei 6 microservizi, coppia JWT `RS256` e `backend.env`. |
| [run_tests.sh](./run_tests.sh) | Runner modulare per eseguire test per singolo servizio/componente (`unit`, `component`, `service`, `system`, `integration`, `lint`, `security`) fino alla pipeline completa (`pipeline`). |

---

## 2. Utilizzo

Dalla root del repository:

```bash
# Generazione iniziale o verifica idempotente in ./secrets/
./scripts/generate_secrets.sh

# Rigenerazione forzata di tutti i certificati, chiavi e backend.env
./scripts/generate_secrets.sh --force

# Directory di output personalizzata (es. test o staging locale)
./scripts/generate_secrets.sh --output-dir /percorso/custom
```

Oppure invocando direttamente lo script Python con `uv`:

```bash
uv run python scripts/generate_secrets.py [--output-dir PATH] [--force]
```

### Opzioni CLI

| Flag | Default | Comportamento |
| :--- | :--- | :--- |
| `--output-dir` | `secrets` | Directory di destinazione (creata automaticamente se assente, senza toccare `.gitkeep`). |
| `--force` | `false` | Sovrascrive CA, certificati, chiavi JWT e `backend.env` anche se già presenti. |

---

## 3. Idempotenza e Rigenerazione Parziale

Senza `--force`, lo script preserva i segreti già esistenti su disco e ripara solo ciò che manca:

- **CA (`ca.key`, `ca.crt`)**: riutilizzata se entrambi i file esistono; se manca uno dei due o è attivo `--force`, viene rigenerata la CA e di conseguenza vengono rigenerati tutti i certificati/chiavi dei servizi.
- **Servizi (`<servizio>.key`, `<servizio>.crt`)**: se entrambi esistono e la CA non è cambiata vengono preservati; se manca solo `.crt`, il certificato viene rifirmato dalla CA mantenendo la chiave privata esistente.
- **JWT (`jwt_private.pem`, `jwt_public.pem`)**: se entrambi esistono vengono preservati; se manca solo `jwt_public.pem`, viene derivato dalla chiave privata esistente così da restare accoppiato.
- **`backend.env`**: preservato se già presente; ricreato solo se assente o con `--force`.

---

## 4. Artefatti Generati (17 File)

### Autorità di Certificazione e TLS (RSA 2048, SHA-256)

- **`ca.key`, `ca.crt`**: CA root self-signed X.509 v3 (`CN=MESA-Root-CA`, validità `3650` giorni, `BasicConstraints ca=True`, `KeyUsage key_cert_sign + crl_sign`).
- **`<servizio>.key`, `<servizio>.crt`** per ciascuno dei 6 servizi (`gateway`, `registration`, `login`, `cards_team`, `duels`, `logger`):
  - Chiavi private in formato PKCS#8 PEM non cifrato (`65537`, `2048` bit).
  - Certificati server X.509 v3 firmati dalla CA root (validità `365` giorni, `ExtendedKeyUsage ServerAuth`).
  - **SAN (`SubjectAlternativeName`)**: `DNS:<servizio>`, `DNS:localhost`, `IP:127.0.0.1`.

### Firma JWT (`RS256`)

- **`jwt_private.pem`**: chiave privata RSA 2048 (PKCS#8 PEM) usata dal servizio `login` per firmare i token `RS256`.
- **`jwt_public.pem`**: chiave pubblica corrispondente (`SubjectPublicKeyInfo` PEM) montata in sola lettura dai servizi che verificano i JWT.

### Variabili d'Ambiente (`backend.env`)

File `KEY=VALUE` non quotato caricato da `compose.yaml` tramite `env_file`:

| Variabile | Descrizione |
| :--- | :--- |
| `INTERNAL_SERVICE_TOKEN` | Token condiviso casuale (`secrets.token_urlsafe(32)`) per autenticare le rotte `/internal/*` (`X-Internal-Service-Token`). |
| `PASSWORD_PEPPER` | Pepper crittografico condiviso (`secrets.token_urlsafe(32)`) per l'hashing Argon2id delle password. |
| `DB_MASTER_KEY` | Chiave master a 32 byte codificata URL-safe Base64 (`AES-256-GCM` / `HKDF`). |
| `MONGO_INITDB_ROOT_USERNAME` | Utente amministratore iniziale di MongoDB (`mongo_admin`). |
| `MONGO_INITDB_ROOT_PASSWORD` | Password random esadecimale (`secrets.token_hex(24)`) usata dal bootstrap di `logger-mongo`. |
| `MONGO_APP_USERNAME` | Utente applicativo non-root su `mesa_logs` (`logger_user`). |
| `MONGO_APP_PASSWORD` | Password random esadecimale (`secrets.token_hex(24)`) per `logger_user`. |
| `MONGO_DB` | Nome del database MongoDB dedicato (`mesa_logs`). |
| `MONGO_URI` | URI completa per `logger` (`mongodb://logger_user:<password>@logger-mongo:27017/mesa_logs?authSource=mesa_logs`). |

---

## 5. Modello Permessi e Container Non-Root (`UID 10001`)

Tutti i microservizi Python girano nei container come `USER appuser` (`UID 10001`). Lo script applica tre profili di permessi tramite `apply_file_permissions`:

| Categoria | File | Permessi applicati |
| :--- | :--- | :--- |
| **`public`** | `ca.crt`, `*.crt`, `jwt_public.pem` | `0o644` |
| **`host_private`** | `ca.key`, `backend.env` | `0o600` (non montati come file chiavi nei container applicativi) |
| **`container_private`** | `*.key` dei 6 servizi, `jwt_private.pem` | Prima `0o600`, poi ACL di sola lettura `setfacl -m u:10001:r`. Se `setfacl` manca dal `PATH` o fallisce sul filesystem corrente, applica fallback automatico a `0o644` con warning a stdout così i container `UID 10001` possono leggere i file montati `:ro`. |

---

## 6. Verifica

```bash
# System test dedicati (esecuzione temporanea in tmp_path, nessun impatto su ./secrets/)
./scripts/run_tests.sh system -v

# Scansione sicurezza statica sullo script
uv run --with bandit==1.9.4 bandit -r scripts -ll -ii
```

# Struttura del Progetto Mesa-Dictator

## 1. Sintesi dell'Esplorazione (Cosa fa il progetto)

Dall'analisi incrociata delle 3 cartelle esistenti (`cards/`, `documents/`, `frontend/`), del [README.md](file:///home/mario/Github/Mesa-Dictator/README.md) e di tutto il materiale didattico del corso di **Advanced Software Engineering (ASE)** (Lab 1–10 e Slide 1–14) emerge il quadro completo del progetto:

1. **Dominio del Progetto (`documents/` + `cards/`)**:
   - **Mesa-Dictator** è l'implementazione del progetto finale per il corso di *Advanced Software Engineering (ASE)* ([functional_requirements_updated.pdf](file:///home/mario/Github/Mesa-Dictator/documents/functional_requirements_updated.pdf) e [project-kickoff-updated.pdf](file:///home/mario/Github/Mesa-Dictator/documents/project-kickoff-updated.pdf)), basato sulle specifiche **"Monster Tamers"**.
   - I "mostri" collezionabili sono **19 dittatori storici** (i cui ritratti `388x515` sono già tutti presenti in `cards/img/`), ciascuno caratterizzato da:
     - **Fazione politica**: Destra (`DX` / `Right`) o Sinistra (`SX` / `Left`) — al primo login il giocatore sceglie la fazione (**US-08**) e riceve uno **starter pack di 5 carte** (**US-06**).
     - **Livello / Rarità**: `Level 1` (cornice verde), `Level 2` (cornice blu), `Level 3` (cornice oro), usati anche per pesare la probabilità di ricompensa a fine scontro in base alla difficoltà (**US-12**).
     - **Statistiche di combattimento**: `Vita` (HP), `Attacco`, `Difesa`, `Carisma`, `Paese` e `Abilità passiva` (es. *Propaganda Radiofonica* in [card-adolf-hitler-bozza.json](file:///home/mario/Github/Mesa-Dictator/cards/card-adolf-hitler-bozza.json)).
   - **Core Loop di Gioco** ([acceptance-criteria.pdf](file:///home/mario/Github/Mesa-Dictator/documents/acceptance-criteria.pdf) e [project-backlog.pdf](file:///home/mario/Github/Mesa-Dictator/documents/project-backlog.pdf)):
     - Registrazione/Login con sessione protetta da **OAuth2 + JWT** (**US-01..05**).
     - Consultazione del **Catalogo globale** e della **Collezione personale** (**US-09..11**).
     - **Team Building** con validazione rigorosa di **esattamente 5 carte possedute** (**US-14..16**).
     - **Scontri PvE a turni (Encounters)**: scelta dello scontro (**US-17**), schieramento di **3 carte in campo + 2 in riserva** (**US-18**), azioni a turni (`attack`, `swap`, `escape` — **US-21, US-22**), persistenza dello stato a ogni turno per **crash recovery** (**US-25**), vittoria quando tutte le 5 carte avversarie scendono a `0 HP` (**US-19**), riscatto carta premio (**US-12, US-20**) e **Storico match con statistiche** (**US-23, US-24**).
     - Le storie **US-07**, **US-13**, **US-26** e **US-27** sono marcate come `NOT SUPPORTED` in [acceptance-criteria.pdf](file:///home/mario/Github/Mesa-Dictator/documents/acceptance-criteria.pdf).

2. **Architettura Backend a 8 Microservizi (`documents/rotte-API/` e `documents/architetture/`)**:
   - Definita in dettaglio in [bozza-rotte-api.md](file:///home/mario/Github/Mesa-Dictator/documents/rotte-API/bozza-rotte-api.md) e illustrata in [architettura_8_microservizi.png](file:///home/mario/Github/Mesa-Dictator/documents/rotte-API/architettura_8_microservizi.png) e [bozza-2-Architettura-auth.png](file:///home/mario/Github/Mesa-Dictator/documents/architetture/bozza-2-Architettura-auth.png):
     1. **API Gateway** (unico punto di ingresso HTTPS esposto per il frontend, verifica/propaga JWT, rate limiting).
     2. **Registration Service** (registrazione utente, password hashing `scrypt`, aggiornamento Bloom Filter, assegnazione starter pack).
     3. **Auth Service** (OAuth2/JWT `RS256` login, logout, refresh, introspection, gestione profilo/avatar, **Redis Cache + Bloom Filter** ricostruito ogni 5 min).
     4. **Collection & Catalogue Service** (catalogo pubblico, collezione utente, starter pack `Right`/`Left`, estrazione pesata reward).
     5. **Team Service** (gestione e validazione del mazzo di 5 carte possedute).
     6. **Encounter Service** (motore di battaglia PvE a turni 3+2, stato attivo per crash recovery, trigger reward e history).
     7. **History Service** (registro immutabile dei match conclusi e statistiche dettagliate).
     8. **DB Manager Service** (unico servizio con accesso al DB SQL, crittografia at-rest con `Fernet`, rotte CRUD interne `/db/*`).

3. **Stato Attuale di `cards/` e `frontend/`**:
   - In `cards/` ci sono i 19 ritratti in `cards/img/`, le cornici SVG/PNG in `cards/assets/frames/`, i simboli `DX`/`SX` in `cards/assets/symbols/`, il template [card-template.cct](file:///home/mario/Github/Mesa-Dictator/cards/assets/card-template.cct) e 3 bozze Card Conjurer ([card-adolf-hitler-bozza.json](file:///home/mario/Github/Mesa-Dictator/cards/card-adolf-hitler-bozza.json), [card-augusto-pinochet-bozza.json](file:///home/mario/Github/Mesa-Dictator/cards/card-augusto-pinochet-bozza.json), [card-pol-pot-bozza.json](file:///home/mario/Github/Mesa-Dictator/cards/card-pol-pot-bozza.json)).
   - In `frontend/` è presente lo scaffolding base **SvelteKit 3 + Svelte 5 (Runes) + TypeScript + Vite 8** ([package.json](file:///home/mario/Github/Mesa-Dictator/frontend/package.json), [vite.config.ts](file:///home/mario/Github/Mesa-Dictator/frontend/vite.config.ts), [+layout.svelte](file:///home/mario/Github/Mesa-Dictator/frontend/src/routes/+layout.svelte), [+page.svelte](file:///home/mario/Github/Mesa-Dictator/frontend/src/routes/+page.svelte)). Come richiesto da [functional_requirements_updated.pdf](file:///home/mario/Github/Mesa-Dictator/documents/functional_requirements_updated.pdf), il frontend dovrà girare in un container Docker standalone **esterno** alla rete Docker Compose del backend, comunicando esclusivamente con l'API Gateway su HTTPS.

---

## 2. Albero Attuale della Codebase (Stato Esistente)

```text
Mesa-Dictator/
├── .gitignore
├── README.md
├── cards/
│   ├── Card-Adolf-Hitler-bozza.png
│   ├── Card-Augusto-Pinochet-bozza.png
│   ├── Card-Pol-Pot-bozza.png
│   ├── card-adolf-hitler-bozza.json
│   ├── card-augusto-pinochet-bozza.json
│   ├── card-pol-pot-bozza.json
│   ├── assets/
│   │   ├── card-template.cct
│   │   ├── frames/
│   │   │   ├── angular_pokemon_frame.png
│   │   │   ├── angular_pokemon_frame.svg
│   │   │   ├── angular_pokemon_frame_blue.png
│   │   │   ├── angular_pokemon_frame_blue.svg
│   │   │   ├── angular_pokemon_frame_green.png
│   │   │   └── angular_pokemon_frame_green.svg
│   │   └── symbols/
│   │       ├── symbol-level-1-DX.svg
│   │       ├── symbol-level-1-SX.svg
│   │       ├── symbol-level-2-DX.svg
│   │       ├── symbol-level-2-SX.svg
│   │       ├── symbol-level-3-DX.svg
│   │       └── symbol-level-3-SX.svg
│   └── img/
│       ├── castro.jpeg
│       ├── ceausescu.jpeg
│       ├── duvalier.jpeg
│       ├── franco.jpeg
│       ├── gheddafi.jpeg
│       ├── hitler.jpeg
│       ├── idi_amin.jpeg
│       ├── kim_il_sung.jpeg
│       ├── mao_zedong.jpeg
│       ├── marcos.jpeg
│       ├── mengistu.jpeg
│       ├── milosevic.jpeg
│       ├── mobutu.jpeg
│       ├── mussolini.jpeg
│       ├── pinochet.jpeg
│       ├── pol_pot.jpeg
│       ├── saddam_hussein.jpeg
│       ├── salazar.jpeg
│       └── stalin.jpeg
├── documents/
│   ├── acceptance-criteria.pdf
│   ├── functional_requirements_updated.pdf
│   ├── project-backlog.pdf
│   ├── project-kickoff-updated.pdf
│   ├── struttura-progetto.md
│   ├── struttura-progetto.pdf
│   ├── altro/
│   │   ├── Monster_Tamers_Backlog.ods
│   │   └── Monster_Tamers_Backlog_1.xlsx
│   ├── architetture/
│   │   ├── Bozza-architettura-monolite.drawio
│   │   ├── Bozza-architettura-monolite.png
│   │   ├── bozza-1-Architettura-auth.drawio
│   │   ├── bozza-1-Architettura-auth.png
│   │   ├── bozza-2-Architettura-auth.drawio
│   │   └── bozza-2-Architettura-auth.png
│   └── rotte-API/
│       ├── architettura_8_microservizi.dot
│       ├── architettura_8_microservizi.png
│       ├── architettura_8_microservizi.svg
│       ├── bozza-rotte-api.md
│       ├── bozza-rotte-api.pdf
│       ├── bozza-rotte-api.typ
│       └── make_doc.py
└── frontend/
    ├── .npmrc
    ├── .vscode/
    │   └── extensions.json
    ├── README.md
    ├── package-lock.json
    ├── package.json
    ├── tsconfig.json
    ├── vite.config.ts
    ├── src/
    │   ├── app.d.ts
    │   ├── app.html
    │   ├── lib/
    │   │   ├── index.ts
    │   │   └── assets/
    │   │       └── favicon.svg
    │   └── routes/
    │       ├── +layout.svelte
    │       └── +page.svelte
    └── static/
        └── robots.txt
```

---

## 3. Convenzioni Tecniche, Pattern e Requisiti dal Corso ASE (Lab 1–10 & Slide 1–14)

L'analisi dei laboratori (1–10) e delle slide teoriche (1–14) impone scelte architetturali, librerie e convenzioni di repository precise che integrano e raffinano la struttura del progetto:

### 3.1 Stack Microservizi, Convenzioni Flask & Docker (Lab 3, 4, 5, 8, 9)
- **Framework e Convenzione Entry-Point**: **Flask** (`Flask==3.1.0` o versione bloccata con `==` in `requirements.txt`), con entry-point **`app.py`** nella radice di ciascun microservizio (`app = Flask(__name__)`) in ascolto interno sulla porta **`5005`**, separando le rotte HTTP (`app.py` / `routes/`) dalla business logic pura (moduli testabili in isolamento senza Flask) e dal layer dati.
- **Formato Errori & OpenAPI**: contratto formale **`openapi.yaml`** (`3.0.0` / `3.1.0` con `additionalProperties: false`, `operationId`, esempi `2xx`/`4xx`/`5xx`) in ogni microservizio e helper JSON uniforme `{"error": "<code>", "message": "<text>"}`.
- **`Dockerfile` Hardened & `.dockerignore`**:
  - Immagine base **`FROM python:3.12-slim`**, ottimizzazione layer (`COPY requirements.txt .` + `RUN pip install --no-cache-dir -r requirements.txt` prima di `COPY . .`).
  - Esecuzione in **user mode (non-root)** per soddisfare Trivy (`DS-0002`) e il *Least Privilege Principle*: `RUN useradd --system --uid 10001 --no-create-home app` e `USER app`.
  - Avvio TLS in exec-form: `CMD ["flask", "--app", "app", "run", "--host=0.0.0.0", "--port=5005", "--cert=/run/secrets/cert", "--key=/run/secrets/key"]`.
  - Ogni microservizio possiede il proprio **`.dockerignore`** (escludendo `.git`, `.venv/`, `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `.env`, `data/`, `tests/`, `secrets/`).
- **`compose.yaml` & Healthcheck**:
  - File **`compose.yaml`** nella root del progetto: **solo `api-gateway`** espone `ports:` verso l'host (`localhost`). Tutti i servizi interni e `redis` (`image: redis:7-alpine`) comunicano esclusivamente nella rete Docker Compose interna tramite **service name** (`https://<service>:5005`).
  - Poiché `python:3.12-slim` non include `curl`, gli healthcheck dei container Python usano `python -c` tramite YAML anchor (`x-health: &health`) con `ssl.create_default_context(cafile='/run/secrets/ca')`, combinati con `depends_on: condition: service_healthy`.
  - **Redis TLS**: porta in chiaro disabilitata (`--port 0`), solo TLS (`--tls-port 6379`), `--appendonly yes` e password letta da `/run/secrets/redis_password`; `auth-service` è l'unico proprietario di Redis e `db-manager` è l'unico proprietario del DB SQL.

### 3.2 Data Security, Hardening & Access Security (Lab 8 & Lab 10)
- **Segreti e Certificati (`scripts/make-secrets.sh` + `secrets/` + Docker Secrets)**:
  - **Nessun segreto committato nel repository** (`secrets/` in `.gitignore`, generato da `scripts/make-secrets.sh` localmente e nei runner CI).
  - Lo script genera:
    1. Certificati X.509 self-signed per ciascuno degli 8 microservizi + `redis` con estensione obbligatoria `subjectAltName=DNS:<service>,DNS:localhost,IP:127.0.0.1`, più il trust store condiviso `ca-bundle.pem`.
    2. Coppia RSA 2048-bit `jwt_private.pem` / `jwt_public.pem` per firma asimmetrica JWT **`RS256`**.
    3. `redis_password` e `data_key` (chiave simmetrica URL-safe base64 per **`Fernet`**).
    4. `chmod 644 secrets/*` affinché l'utente non-root `app` (`uid 10001`) possa leggere `/run/secrets/*` montati come **Docker Secrets** nel `compose.yaml` (mai tramite variabili d'ambiente).
- **Hardening Applicativo (`secure.py`)**:
  - Presente in ogni microservizio (e/o derivato da `common/secure.py`) con funzione `harden(app)`:
    - Limite dimensione payload (`MAX_CONTENT_LENGTH = 10_000` -> `413 payload_too_large`).
    - `StrictJSON(DefaultJSONProvider)` su `app.json` per rifiutare `NaN`, `Infinity` e float non finiti (`math.isfinite`).
    - Validazione *allow-list* con approccio **reject, do not repair** (`400`): `is_clean_text` (`len <= 1000` e `.isprintable()` per bloccare `\n`/`\r`/`\x00` contro log injection CWE-117) e `is_number` (escludendo `bool`, dato che in Python `isinstance(True, int)` è `True`).
    - Decorator `@requires(...)` per **autorizzazione decentralizzata** su tutti i microservizi interni (che verificano il Bearer JWT inoltrato dal Gateway e controllano `sub` / `roles`, evitando il *confused deputy problem*).
- **Crittografia & Hashing**:
  - **Password Hashing**: `hashlib.scrypt` (`N=2**14, r=8, p=1`, salt 16 byte) + confronto in tempo costante `hmac.compare_digest` + `DUMMY_HASH` per prevenire user enumeration e timing attack, con limite massimo lunghezza password (128 caratteri).
  - **OAuth2 & JWT `RS256` (`PyJWT[crypto]`)**: login (`POST /api/auth/login` / `POST /token`) su `auth-service` (unico container che monta `jwt_private`), emissione token `RS256` con claims obbligatorie (`iss`, `aud`, `sub`, `iat`, `exp`, `roles`), verifica con `jwt_public` (modalità `local`) o endpoint `/introspect` + blacklist su Redis (modalità `introspect` per logout/scadenza **US-05**).
  - **Encryption at Rest**: `db-manager` cifra i dati sensibili su DB tramite `cryptography.fernet.Fernet` usando `/run/secrets/data_key` gestendo `InvalidToken`.

### 3.3 Testing a 4 Livelli & Pipeline DevOps / Security Analysis (Lab 6, 7, 9)
- **Level 1 — Unit Tests (`pytest`)**: in `tests/` di ogni microservizio per funzioni pure (logica combattimento, calcolo danni/RNG, validazione team, `scrypt`, sanitizzazione) senza Flask né rete.
- **Level 2 — Component Tests Out-of-Process (`compose.<service>.yaml` + `*-stub` + Bruno)**:
  - File dedicati `compose.<service>.yaml` (`name: ase-<service>`, porte host dedicate es. `5001/5002`) che avviano in isolamento il microservizio target e un container **Test Double (`service-stub/`)** che espone le rotte interne reali più `GET /__calls` (spy), `POST /__reset`, `GET /health` e risposte simulate di errore `500` (tradotte in `502`) e lentezza (`time.sleep(5)` -> `504 upstream_timeout`).
  - Test eseguiti con **Bruno v4** (formato **OpenCollection YAML** in `tests/bruno/opencollection.yml`, `environments/`, sottocartelle `<service>/` e `<service>-stub/`).
- **Level 3 — Integration, Security & Access Tests (`Bruno` + `tests/test_service.py`)**:
  - Le stesse richieste Bruno vengono rieseguite sull'intero stack `compose.yaml` con `--env integration` puntando a `https://localhost:5005`, includendo le suite `security/` (input ostili: `NaN`, `Infinity`, overflow, control char, payload oversize) e `access/` (nessun token -> `401`, ruolo errato -> `403`, token scaduto o `alg: none` -> `401`).
- **Level 4 — Load Testing (`locustfile.py`)**: in root (e/o copiato in `docs/performance/`), simula utenti concorrenti sul core loop puntando solo al Gateway con `self.client.verify = "secrets/ca-bundle.pem"` (escluso dalla CI).
- **CI/CD (`.github/workflows/ci.yml` + `.github/dependabot.yml`)**:
  - **Job 1 (`tests`)**: `sh scripts/make-secrets.sh`, installazione `@usebruno/cli`, component test sui `compose.<service>.yaml` con `--cacert`, poi `docker compose up --build -d --wait`, seeding utenti/carte e integration/security/access test con Bruno (includendo `docker compose logs` su failure e `down` con `if: always()`).
  - **Job 2 (`security`)**: `bandit -r . -x ./tests --severity-level medium` (evitando `B501`/`B113` su `requests` senza `verify=CA_BUNDLE` e `timeout`), `pip-audit -r` su ogni `requirements.txt`, e `trivy fs --scanners secret .` (con eventuale `trivy-secret.yaml` per i token fittizi nei test Bruno).
  - **Job 3 (`images`)**: matrix su tutti i microservizi per eseguire `trivy image --severity CRITICAL,HIGH --ignore-unfixed` e `trivy config` su ogni `Dockerfile`.

### 3.4 Eliminazione degli Architectural Smells (Slide 8) & Security Smells (Slide 14)
| Smell di Riferimento (Slide 8 & 14) | Soluzione Adottata in *Mesa-Dictator* |
| :--- | :--- |
| **Multiple services in one container** (Slide 8) | Ogni microservizio (8 backend + `redis`) gira in un proprio container isolato; `frontend/` gira in un container standalone esterno. |
| **No API Gateway / Publicly Accessible Microservices** (Slide 8 & 14) | Solo `api-gateway` espone porte sull'host; i restanti 7 microservizi e `redis` sono raggiungibili solo nella rete interna Docker Compose. |
| **Endpoint-based service interaction** (Slide 8) | Unica eccezione esplicitamente ammessa dalle specifiche d'esame (hostname statici Docker Compose). |
| **Wobbly service interaction** (Slide 8) | `https_client.py` impone **timeout espliciti** e **Circuit Breaker** su tutte le chiamate REST sincrone tra microservizi (traducendo guasti/ritardi in `502`/`503`/`504`). |
| **Shared persistence** (Slide 8) | Refactoring **Add Data Manager**: solo `db-manager` accede al DB SQL e solo `auth-service` accede a `redis`; nessuno condivide lo storage direttamente. |
| **ESB misuse** (Slide 8) | Comunicazione diretta con REST/JSON leggeri su HTTPS. |
| **Insufficient Access Control / Multiple Auth / Centralized Auth** (Slide 14) | OAuth2 Password Grant + **JWT `RS256`** con `auth-service` unico emittente e **autorizzazione decentralizzata** (`@requires`) sui servizi interni. |
| **Unnecessary Privileges / Hardcoded Secrets / Non-Encrypted Data / Non-Secured Comms** (Slide 14) | `USER app` (uid 10001) in tutti i `Dockerfile`; **Docker Secrets** da `secrets/`; **Fernet** at-rest in `db-manager` + **`scrypt`** per le password; **HTTPS TLS** su tutte le tratte (incluso Redis TLS). |

---

## 4. Struttura Visuale Proposta del Progetto Completo (Target Architecture)

La struttura seguente allinea l'architettura a 8 microservizi ([bozza-rotte-api.md](file:///home/mario/Github/Mesa-Dictator/documents/rotte-API/bozza-rotte-api.md)) con le specifiche ufficiali ([functional_requirements_updated.pdf](file:///home/mario/Github/Mesa-Dictator/documents/functional_requirements_updated.pdf)) e con tutte le convenzioni dei Lab 1–10 e delle Slide 1–14:

```text
Mesa-Dictator/
├── .github/
│   ├── dependabot.yml                       # Monitoraggio automatico dipendenze (pip, docker, github-actions - Lab 9)
│   └── workflows/
│       ├── ci.yml                           # Pipeline ASE: Job tests (Bruno component+integration), Job security (Bandit+pip-audit+Trivy fs), Job images (matrix Trivy)
│       └── ci-frontend.yml                  # Verifica standalone frontend: svelte-check, vite build, npm audit e Trivy image/config
│
├── .gitignore                               # Ignora .venv/, __pycache__/, .pytest_cache/, .env, secrets/, data/
├── INTERNAL_APIS.md                         # Documentazione contratti HTTP/HTTPS interni tra gli 8 microservizi (convenzione Lab 6-10)
├── README.md                                # Quick-start guide: make-secrets.sh, compose up, avvio frontend standalone, esecuzione test
├── compose.yaml                             # Stack principale (8 microservizi + redis TLS) con Docker Secrets, x-health HTTPS e depends_on healthy
├── compose.collection.yaml                  # Component test isolato: collection-service + service-stub (name: ase-collection, porte 5001/5002)
├── compose.team.yaml                        # Component test isolato: team-service + service-stub (name: ase-team, porte 5003/5004)
├── compose.encounter.yaml                   # Component test isolato: encounter-service + service-stub (name: ase-encounter, porte 5006/5007)
├── locustfile.py                            # Level 4 Load Testing Locust contro l'API Gateway HTTPS (verify="secrets/ca-bundle.pem")
├── pytest.ini                               # Configurazione pytest ([pytest] testpaths = tests)
├── trivy-secret.yaml                        # Eccezioni controllate per Trivy secret scan su eventuali token fittizi nei test Bruno (Lab 10)
│
├── scripts/
│   ├── make-secrets.sh                      # Genera cert/key X.509 (SAN DNS:<svc>,localhost,127.0.0.1), ca-bundle.pem, RSA JWT, data_key, redis_password (chmod 644)
│   ├── seed-dev-data.sh                     # Script opzionale per seed utenti/carte in ambiente dev e CI prima dei test Bruno
│   └── seed_cards.py                        # Valida i dati delle 19 carte e genera/verifica catalog_seed.json ed encounters_seed.json
│
├── secrets/                                 # (Generata da make-secrets.sh, esclusa da git, montata via Docker Secrets in /run/secrets/*)
│   └── .gitkeep
│
├── cards/                                   # Asset grafici, template Card Conjurer e dati seed delle 19 carte
│   ├── catalog_seed.json                    # Dati strutturati dei 19 dittatori (id, name, faction DX/SX, level 1..3, hp, attack, defense, charisma, passive)
│   ├── encounters_seed.json                 # Template scontri PvE (Easy/Medium/Hard, 5 carte avversarie, prob. fuga, pesi rarità reward)
│   ├── Card-Adolf-Hitler-bozza.png
│   ├── Card-Augusto-Pinochet-bozza.png
│   ├── Card-Pol-Pot-bozza.png
│   ├── card-adolf-hitler-bozza.json
│   ├── card-augusto-pinochet-bozza.json
│   ├── card-pol-pot-bozza.json
│   ├── assets/
│   │   ├── card-template.cct
│   │   ├── frames/                          # Cornici SVG/PNG (Level 1 verde, Level 2 blu, Level 3 oro)
│   │   └── symbols/                         # Bollini SVG (Level 1..3 x DX/SX)
│   └── img/                                 # I 19 ritratti JPEG (388x515) serviti da Collection & Catalogue Service
│
├── common/                                  # Modulo condiviso copiato nei build context Docker dei servizi (o sincronizzato nei servizi)
│   ├── secure.py                            # harden(app): StrictJSON, MAX_CONTENT_LENGTH (413), is_clean_text, is_number, @requires JWT RS256
│   └── https_client.py                      # Wrapper requests con verify=/run/secrets/ca, timeout espliciti e Circuit Breaker (anti-Wobbly smell)
│
├── api-gateway/                             # [1] API GATEWAY (Unico container con porta esposta su localhost:5005)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), CMD flask --cert=/run/secrets/cert --key=/run/secrets/key
│   ├── requirements.txt                     # Dipendenze bloccate con == (Flask==3.1.0, requests==..., PyJWT[crypto]==...)
│   ├── openapi.yaml                         # Contratto OpenAPI 3.1.0 pubblico di tutte le rotte /api/* (additionalProperties: false)
│   ├── app.py                               # Entry-point Flask porta 5005: routing verso i 7 servizi interni, rate limiting, pass-through Auth Bearer
│   ├── secure.py                            # Hardening input (413, StrictJSON) + pre-verifica JWT RS256 (401/403) prima di inoltrare
│   ├── https_client.py                      # Client HTTPS con timeout, verifica CA e Circuit Breaker verso i servizi interni
│   └── tests/
│       └── test_gateway.py                  # Unit test Flask test_client (routing, 401/403, circuit breaker)
│
├── registration-service/                    # [2] REGISTRATION SERVICE (US-01, US-06, US-08)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), HTTPS /run/secrets/cert|key
│   ├── requirements.txt                     # Flask==..., requests==...
│   ├── openapi.yaml                         # OpenAPI 3.1.0
│   ├── app.py                               # Rotte /health, POST /api/auth/register, /register-with-starter, GET /check-username
│   ├── secure.py                            # harden(app), validazione username/password (max 128 char, reject do not repair)
│   ├── password_hasher.py                   # Hashing sicuro con hashlib.scrypt (N=2**14, r=8, p=1) + salt 16 byte
│   ├── registration_logic.py                # Orchestrazione Saga: crea utente su DB Manager, notifica Auth (Bloom Filter) e Collection (starter)
│   └── tests/
│       └── test_registration.py             # Level 1 Unit Test (scrypt, validazione input, orchestrazione)
│
├── auth-service/                            # [3] AUTH SERVICE (OAuth2/JWT RS256, Profilo, Redis TLS & Bloom Filter - US-02..05)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), monta Docker secret jwt_private, jwt_public, redis_password
│   ├── requirements.txt                     # Flask==..., PyJWT[crypto]==..., redis==..., requests==...
│   ├── openapi.yaml                         # OpenAPI 3.1.0
│   ├── app.py                               # /health, POST /login (/token), /logout, /refresh, /introspect, GET /session, /profile/*, /internal/*
│   ├── secure.py                            # harden(app), @requires JWT RS256, anti-timing DUMMY_HASH + hmac.compare_digest
│   ├── jwt_manager.py                       # Emissione/verifica JWT RS256 (iss, aud, sub, iat, exp, roles) + revoca in Redis blacklist
│   ├── redis_storage.py                     # Unico owner di Redis (TLS --tls-port 6379, ssl_ca_certs=/run/secrets/ca): session cache + Bloom Filter (rebuild 5m)
│   └── tests/
│       └── test_auth.py                     # Level 1 Unit Test (JWT RS256, scrypt verify, anti-timing, blacklist)
│
├── collection-service/                      # [4] COLLECTION & CATALOGUE SERVICE (US-06, US-08, US-09, US-10, US-11, US-12)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), HTTPS /run/secrets/cert|key
│   ├── requirements.txt                     # Flask==..., PyJWT[crypto]==..., requests==...
│   ├── openapi.yaml                         # OpenAPI 3.1.0
│   ├── app.py                               # /health, /api/catalogue/*, /api/collection/*, /internal/collections/{uid}/starter|reward|verify-ownership
│   ├── secure.py                            # harden(app), @requires JWT RS256 (controllo corrispondenza sub == uid)
│   ├── starter_pack_service.py              # Logica pura selezione 5 carte iniziali per fazione DX (Right) o SX (Left)
│   ├── reward_rng_service.py                # Logica pura estrazione pesata rarità (Level 1/2/3) in base alla difficulty
│   └── tests/
│       └── test_collection.py               # Level 1 Unit Test (distribuzione reward RNG, starter DX/SX)
│
├── team-service/                            # [5] TEAM SERVICE (US-14, US-15, US-16)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), HTTPS /run/secrets/cert|key
│   ├── requirements.txt                     # Flask==..., PyJWT[crypto]==..., requests==...
│   ├── openapi.yaml                         # OpenAPI 3.1.0
│   ├── app.py                               # /health, GET/POST /api/team, PUT /cards/replace, POST /cards/add, DELETE /cards/{id}, /validate, /internal/*
│   ├── secure.py                            # harden(app), @requires JWT RS256
│   ├── team_validator.py                    # Logica pura validazione: esattamente 5 carte + verifica ownership via Collection Service
│   └── tests/
│       └── test_team.py                     # Level 1 Unit Test (boundary values: 0, 4, 5, 6 carte, duplicati, non possedute)
│
├── encounter-service/                       # [6] ENCOUNTER SERVICE (PvE Battle Engine 3+2 & Crash Recovery - US-17..22, US-25)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), HTTPS /run/secrets/cert|key
│   ├── requirements.txt                     # Flask==..., PyJWT[crypto]==..., requests==...
│   ├── openapi.yaml                         # OpenAPI 3.1.0
│   ├── app.py                               # /health, /api/encounters/available*, /start, /active, /{id}/state|attack|swap|escape|result, /internal/*
│   ├── secure.py                            # harden(app), @requires JWT RS256
│   ├── combat_engine.py                     # Logica pura danni (Attacco, Difesa, Carisma, Abilità passiva), KO e vittoria a 0 HP
│   ├── ai_opponent.py                       # Logica pura turno AI avversaria PvE
│   ├── state_recovery.py                    # Persistenza stateless ad ogni turno verso DB Manager per crash recovery (US-25)
│   └── tests/
│       └── test_encounter.py                # Level 1 Unit Test (combat engine, 3+2 deploy, win at 0 HP, escape RNG)
│
├── history-service/                         # [7] HISTORY SERVICE (US-23, US-24)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), HTTPS /run/secrets/cert|key
│   ├── requirements.txt                     # Flask==..., PyJWT[crypto]==..., requests==...
│   ├── openapi.yaml                         # OpenAPI 3.1.0
│   ├── app.py                               # /health, GET /api/history/encounters, GET /api/history/encounters/{id}, POST /internal/history/encounters
│   ├── secure.py                            # harden(app), @requires JWT RS256
│   ├── stats_aggregator.py                  # Logica pura aggregazione e formattazione statistiche match (danni, KO, turni, reward)
│   └── tests/
│       └── test_history.py                  # Level 1 Unit Test
│
├── db-manager/                              # [8] DB MANAGER SERVICE (Add Data Manager refactoring + Fernet Encryption at Rest)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), monta data_key secret e volume /app/data
│   ├── requirements.txt                     # Flask==..., SQLAlchemy==..., cryptography==...
│   ├── openapi.yaml                         # OpenAPI 3.1.0 delle rotte interne /db/*
│   ├── app.py                               # /health e blueprint/rotte CRUD interne (/db/users/*, /catalogue/*, /collections/*, /teams/*, /encounters/*, /history/*)
│   ├── secure.py                            # harden(app) + verifica token/chiamante interno
│   ├── models.py                            # Schema SQLAlchemy parametrizzato (User, CardCatalogue, UserCollection, Team, EncounterTemplate, ActiveEncounter, EncounterHistory)
│   ├── encryption.py                        # Cifratura at-rest con cryptography.fernet.Fernet (/run/secrets/data_key) e gestione InvalidToken
│   ├── seeder.py                            # Popolamento idempotente all'avvio da catalog_seed.json e encounters_seed.json
│   └── tests/
│       └── test_db_manager.py               # Level 1 Unit Test (Fernet encrypt/decrypt, InvalidToken, CRUD su tmp_path)
│
├── service-stub/                            # Test Double (Stub + Spy) riutilizzato nei component test (compose.<service>.yaml - Lab 6)
│   ├── .dockerignore
│   ├── Dockerfile                           # python:3.12-slim, USER app (uid 10001), HTTPS /run/secrets/cert|key
│   ├── requirements.txt                     # Flask==...
│   └── app.py                               # Simula dipendenze (es. DB Manager / Collection / History), espone /__calls, /__reset, /health, error 500 e sleep 5s
│
├── tests/                                   # Suite di Component, Integration, Security e Access Test (Level 2 & 3 - Lab 6, 8, 10)
│   ├── test_service.py                      # Integration tests end-to-end con pytest + requests (verify=secrets/ca-bundle.pem)
│   └── bruno/                               # Collezione Bruno v4 (OpenCollection YAML)
│       ├── .gitignore
│       ├── opencollection.yml               # opencollection: 1.0.0
│       ├── environments/
│       │   ├── collection-component.yml     # collectionUrl=https://localhost:5001, stubUrl=https://localhost:5002
│       │   ├── team-component.yml           # teamUrl=https://localhost:5003, stubUrl=https://localhost:5004
│       │   ├── encounter-component.yml      # encounterUrl=https://localhost:5006, stubUrl=https://localhost:5007
│       │   └── integration.yml              # Tutti gli URL puntano all'API Gateway (https://localhost:5005)
│       ├── auth/                            # Test registrazione, login RS256, profilo, logout (2xx / 4xx)
│       ├── collection/                      # Test catalogo, collezione, starter pack DX/SX (2xx / 4xx)
│       ├── collection-stub/                 # Test interazione collection-service <-> stub (/ __reset, /__calls, 502, 504)
│       ├── team/                            # Test validazione team != 5 carte (2xx / 4xx)
│       ├── team-stub/                       # Test interazione team-service <-> stub (ownership check, errori upstream)
│       ├── encounter/                       # Test start 3+2, attack, swap, escape, win, history (2xx / 4xx)
│       ├── encounter-stub/                  # Test interazione encounter-service <-> stub (crash recovery, timeout 504)
│       ├── security/                        # Test input ostili: NaN, Infinity, overflow, payload >10KB (413), control chars (400)
│       └── access/                          # Test JWT: no token (401), ruolo errato (403), token scaduto (401), alg: none (401)
│
├── frontend/                                # Container standalone (ESTERNO a compose.yaml del backend, US-28)
│   ├── .dockerignore
│   ├── Dockerfile                           # Build multi-stage Node + utente non-root, parla solo con https://localhost:5005
│   ├── .npmrc
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   ├── static/
│   │   ├── robots.txt
│   │   ├── frames/                          # Cornici SVG leggere per il rendering dinamico delle carte
│   │   └── symbols/                         # Simboli SVG (Level 1..3 DX/SX)
│   └── src/
│       ├── app.d.ts
│       ├── app.html
│       ├── lib/
│       │   ├── index.ts
│       │   ├── api/                         # Client HTTP verso https://localhost:5005/api/*
│       │   │   ├── client.ts                # Fetch wrapper con Bearer JWT, refresh token e redirect su 401 (US-05)
│       │   │   ├── auth.api.ts
│       │   │   ├── catalogue.api.ts
│       │   │   ├── collection.api.ts
│       │   │   ├── team.api.ts
│       │   │   ├── encounters.api.ts
│       │   │   └── history.api.ts
│       │   ├── state/                       # Stato reattivo globale con Svelte 5 Runes (.svelte.ts)
│       │   │   ├── auth.svelte.ts           # Utente loggato, JWT token, stato fazione scelta
│       │   │   ├── team.svelte.ts           # Stato del team (5 slot) e esito validazione
│       │   │   └── battle.svelte.ts         # Stato dell'encounter attivo (3 campo + 2 riserva vs 5 avversari)
│       │   ├── types/
│       │   │   └── game.ts                  # Interfacce TypeScript: Card, Faction ('DX'|'SX'), Team, EncounterState, MatchHistory
│       │   └── components/
│       │       ├── Navbar.svelte            # Navigazione principale + profilo/avatar e Logout
│       │       ├── DictatorCard.svelte      # Componente carta (sovrappone cornice SVG Level 1/2/3, ritratto, stats e abilità)
│       │       ├── CardDetailModal.svelte   # Modale dettaglio completo carta (US-11)
│       │       ├── TeamSlotGrid.svelte      # Griglia a 5 slot con banner di validazione (US-14, US-15, US-16)
│       │       ├── BattleField.svelte       # Arena 3 carte in campo + 2 in panchina contro il team avversario (US-18..22)
│       │       └── BattleResultModal.svelte # Schermata esito (win/loss/escaped) e carta premio vinta (US-12, US-20)
│       └── routes/
│           ├── +layout.svelte               # Layout globale, controllo sessione attiva e banner "Riprendi scontro in corso" (US-03, US-25)
│           ├── +page.svelte                 # Dashboard principale / Home
│           ├── login/
│           │   └── +page.svelte             # Form di Login (US-02)
│           ├── register/
│           │   └── +page.svelte             # Registrazione + scelta fazione iniziale Right (DX) / Left (SX) (US-01, US-06, US-08)
│           ├── profile/
│           │   └── +page.svelte             # Modifica nome e upload Avatar (US-04)
│           ├── catalogue/
│           │   └── +page.svelte             # Esplorazione catalogo completo dei 19 dittatori (US-10, US-11)
│           ├── collection/
│           │   └── +page.svelte             # Carte possedute dal giocatore (US-09)
│           ├── team/
│           │   └── +page.svelte             # Creazione, modifica e validazione del Team da 5 carte (US-14, US-15, US-16)
│           ├── encounters/
│           │   ├── +page.svelte             # Lista scontri disponibili (difficoltà, team nemico, reward, prob. fuga - US-17)
│           │   └── [id]/
│           │       └── +page.svelte         # Selezione 3 carte da schierare + Arena di combattimento a turni (US-18..22, US-25)
│           └── history/
│               ├── +page.svelte             # Lista scontri passati con data ed esito (US-23)
│               └── [id]/
│                   └── +page.svelte         # Statistiche dettagliate del singolo match (US-24)
│
├── documents/                               # Documentazione interna di progettazione e analisi (già presente)
│   ├── acceptance-criteria.pdf
│   ├── functional_requirements_updated.pdf
│   ├── project-backlog.pdf
│   ├── project-kickoff-updated.pdf
│   ├── struttura-progetto.md
│   ├── struttura-progetto.pdf
│   ├── altro/
│   ├── architetture/
│   └── rotte-API/
│
└── docs/                                    # Deliverable ufficiali richiesti per la consegna finale dal regolamento ASE
    ├── openapi/                             # Copie/link delle specifiche openapi.yaml di Gateway e microservizi interni
    ├── api-tests/                           # Export / copia collezioni Bruno (component + integration per >= 3 microservizi interni)
    ├── performance/
    │   └── locustfile.py                    # Copia/file test di carico Locust indirizzato esclusivamente all'API Gateway
    ├── ci/
    │   ├── ci.yml                           # Copia dei workflow GitHub Actions (richiesta esplicitamente nelle specifiche)
    │   └── ci-frontend.yml
    └── report/
        ├── Monster_Tamers_Backlog_Final.xlsx
        └── Final_Report.pdf                 # Include sezione dedicata a Architectural Smells (Slide 8), Security Smells (Slide 14) e Locust results
```

---

### Note Chiave sulle Scelte Strutturali
1. **Allineamento diretto con la struttura dei Lab 4–10**: i microservizi sono collocati direttamente in cartelle di primo livello (`api-gateway/`, `auth-service/`, `collection-service/`, `team-service/`, `encounter-service/`, `history-service/`, `registration-service/`, `db-manager/`) anziché annidati sotto `backend/`, seguendo la stessa convenzione di `compose.yaml` e dei job Matrix di `.github/workflows/ci.yml` (`for f in */requirements.txt`). Ogni servizio usa `app.py` (Flask su porta `5005`), `secure.py`, `openapi.yaml`, `.dockerignore` e `Dockerfile` non-root (`USER app`).
2. **Separazione `documents/` vs `docs/`**: le specifiche ufficiali ([functional_requirements_updated.pdf](file:///home/mario/Github/Mesa-Dictator/documents/functional_requirements_updated.pdf), Sezione 5) richiedono esplicitamente una cartella `docs/` contenente le specifiche OpenAPI, le collezioni JSON/YAML di Bruno/Postman per almeno 3 microservizi interni (esclusi Gateway e DB Manager), il file `locustfile.py`, una copia dei `.yml` di GitHub Actions e il Report finale. Mantenere `documents/` per il materiale di lavoro/studio e popolare `docs/` per la consegna soddisfa alla lettera il requisito.
3. **Component Testing con `service-stub/` e `compose.<service>.yaml`**: l'aggiunta di `service-stub/` e dei compose parziali (`compose.collection.yaml`, `compose.team.yaml`, `compose.encounter.yaml`) applica esattamente la metodologia del **Lab 6** e **Lab 7** per verificare in isolamento il comportamento verso dipendenze lente (`504`) o guaste (`502`) senza toccare l'intero stack.
4. **Rendering e Seed delle Carte (`cards/catalog_seed.json`)**: anziché dover esportare manualmente da Card Conjurer tutte le 19 carte PNG ogni volta che si modificano le statistiche (`Vita`, `Attacco`, `Difesa`, `Carisma`), il file `cards/catalog_seed.json` alimenta direttamente il `db-manager` all'avvio, mentre il componente `DictatorCard.svelte` nel frontend può comporre dinamicamente i 19 ritratti `cards/img/*.jpeg` con le 3 cornici SVG (`cards/assets/frames/*.svg`) e i simboli `DX`/`SX`.
5. **Isolamento del Frontend**: il `Dockerfile` dentro `frontend/` rimane indipendente dal `compose.yaml` di root, rispettando il vincolo del corso secondo cui la UI deve girare in un container separato all'esterno della rete Docker Compose del backend e parlare solo con l'`api-gateway` via HTTPS.

# TO-DECIDE

> [!IMPORTANT]
> **Decisioni Finali Approvate dal Gruppo (Stato Chiuso):**
> 1. **Framework & Server:** **FastAPI + Gunicorn (`UvicornWorker` TLS)** su Python 3.12 (`main.py`), con validazione Pydantic v2 (`extra="forbid"`, `allow_inf_nan=False`), OpenAPI generato dal codice e exception handler uniforme `{"error", "message"}`.
> 2. **DB Manager & Cache:** **Eliminati `db-manager` e `redis`**; applicato il pattern **Database-per-Service** con cifratura applicativa `Fernet` at-rest nei rispettivi servizi.
> 3. **Taglio Microservizi (5 backend, escluso `frontend/`):** **`api-gtw`** (stateless), **`auth`** (`register + login + session/profile`), **`game-core`** (`gamelogic/game_fsm + collection + teams`), **`battle`** (`encounter session/crash recovery + history`), **`log-service`** (audit/event logging asincrono non bloccante via `BackgroundTasks`).
> 4. **Isolamento Dati:** **1 database dedicato per ogni servizio stateful** (zero DB condivisi, soli ID logici tra domini).
> 5. **Motore Database:** **Persistenza poliglotta mirata** — **SQLite (`WAL` mode)** per `auth`, `game-core` e `battle`; **PostgreSQL 16 TLS** in container dedicato per `log-service`.

# Decisioni architetturali aperte (Analisi Storica & Trade-off)

## 1. Flask o FastAPI, quale usare?

**Scelta consigliata: Flask (servito con Gunicorn TLS almeno su API Gateway e DB Manager).** Le specifiche lasciano libero il framework, quindi decidono il riuso del codice dei lab (`secure.py`, stub, healthcheck, CI) e il tempo del gruppo. FastAPI toglie boilerplate di validazione e OpenAPI, ma non cambia ciò che viene valutato. Usare Gunicorn (`--certfile`, `--keyfile`) evita il collo di bottiglia del server di sviluppo `flask run` sotto Locust.

### Opzione A: Flask

**Pro**

- Dockerfile, healthcheck, stub per i component test e pipeline CI dei Lab 3–10 sono già costruiti su Flask.
- Minimale e familiare: poca magia, facile da spiegare all'esame.
- Il `test_client` rende semplici gli unit test del Gateway.
- Con la logica pura separata dalle rotte, il framework resta un livello sottile e sostituibile.

**Contro**

- Validazione dell'input manuale (`secure.py`, `is_clean_text`, `is_number`): più codice e più controlli che si possono dimenticare.
- `openapi.yaml` si scrive e si mantiene a mano e può divergere dal codice.
- `flask run` è un server di sviluppo: sotto Locust il Gateway diventa il limite. Serve gunicorn con TLS (`--certfile`, `--keyfile`).
- Async limitato, poco comodo per le chiamate tra servizi.

### Opzione B: FastAPI

**Pro**

- Validazione automatica con Pydantic: `extra='forbid'` equivale a `additionalProperties: false` e il 'reject, do not repair' diventa naturale.
- OpenAPI generato dal codice, quindi sempre allineato (si esporta in CI).
- Async nativo, utile per le chiamate sincrone tra servizi.
- Swagger UI su `/docs` gratis, comoda per le demo.

**Contro**

- Lab, stub e convenzioni sono su Flask: vanno riadattati healthcheck, test double e Dockerfile.
- Il formato errori `{error, message}` richiede exception handler dedicati (di default FastAPI risponde 422).
- Gli esempi 2xx/4xx/5xx richiesti dal corso vanno comunque aggiunti a mano.
- Tempo speso a migrare invece che a testare e scrivere il report.

### Opzione C (alternativa diversa): Go con libreria standard o Gin

**Pro**

- Immagini Docker minuscole e avvio istantaneo.
- TLS nativo nella libreria standard, nessun WSGI server da aggiungere.
- Prestazioni e concorrenza molto superiori, quindi ottimi risultati nel load test.

**Contro**

- Bandit, pip-audit e pytest vanno sostituiti con gosec, govulncheck e `go test`.
- Tutti gli esempi dei lab sono in Python: Dockerfile, healthcheck e stub da riscrivere.
- Curva di apprendimento per un gruppo di 4 con tempo limitato.

## 2. DB Manager risolve 'Shared persistence': conviene tenerlo?

**Scelta consigliata: sì, tenerlo.** Risolve lo smell Shared persistence (Slide 8) con il refactoring Add Data Manager: solo `db-manager` accede ai dati e nessun altro servizio condivide lo storage. Contribuisce anche a Non-Encrypted Data (Slide 14) perché cifra con Fernet in un solo punto. Inoltre, le specifiche (`functional_requirements_updated.pdf`, Sez. 3 e 5) escludono esplicitamente API Gateway e DB Manager dal conteggio dei ≥ 3 microservizi interni per i component test, confermando che il pattern è previsto dal corso. Il limite è che, con un solo database e lo schema di tutti i domini in `models.py`, lo smell è risolto solo sugli accessi: la decisione 4 chiude questo punto.

### Opzione A: tenere DB Manager

**Pro**

- Copre uno smell esplicito delle slide e lo rende dimostrabile nel report.
- Fernet, seeder e migrazioni restano in un solo posto.
- Gli altri servizi non conoscono il motore di database: si può cambiarlo senza toccarli.
- Un punto unico dove controllare chi legge e scrive cosa.

**Contro**

- È un single point of failure: se cade, si ferma tutto.
- Ogni operazione ha un hop in più e la latenza si accumula nelle catene lunghe (Gateway, Encounter, Team, Collection, DB Manager): va mitigata usando `requests.Session()` in `https_client.py` per riutilizzare le connessioni TLS.
- Serve definire come riconosce il chiamante (token di servizio o verifica JWT inoltrato), altrimenti la separazione tra domini è solo di facciata.
- Un bug lì colpisce tutti i servizi, e non conta tra i ≥ 3 microservizi interni richiesti per i component test Bruno.

### Opzione B: eliminarlo, ogni servizio accede al proprio database

**Pro**

- Niente single point of failure e niente hop aggiuntivo.
- Servizi davvero autonomi, con schema che evolve in modo indipendente.
- Un servizio in meno da scrivere, testare e mantenere.

**Contro**

- Si perde la dimostrazione dello smell risolto con Add Data Manager e si rischia una penalizzazione nella valutazione.
- Fernet, seeder e migrazioni vanno replicati in ogni servizio.
- Più volumi e più superficie da proteggere (ogni database cifrato at-rest).

### Opzione C (alternativa diversa): libreria condivisa di accesso ai dati

Un modulo Python comune (come `common/secure.py`) che incapsula cifratura e accesso, importato da ogni servizio, senza servizio dedicato.

**Pro**

- Niente hop di rete e niente nuovo container.
- Cifratura e logica di accesso scritte una volta sola.
- Semplice da testare in unit test.

**Contro**

- Non risolve Shared persistence: ogni servizio continua a collegarsi direttamente al database.
- Ogni servizio deve montare la chiave `data_key` e le credenziali, con più superficie di segreti.
- Un aggiornamento della libreria obbliga a ricostruire tutti i servizi.

## 3. Quali microservizi restano separati e quali unire? Auth e Registration vanno uniti?

**Scelta consigliata: sì, unire Auth e Registration e tenere separati tutti gli altri (7 servizi).** Registration e Auth gestiscono entrambi utenti, credenziali e hashing, e Registration deve già aggiornare il Bloom Filter di Auth. Unendoli sparisce la saga più fragile (utente su DB Manager, poi Auth, poi Collection) e resta una sola chiamata esterna, verso Collection per lo starter pack.

| Servizio | Decisione | Motivo |
| --- | --- | --- |
| API Gateway | Separato | Unico punto esposto, verifica il JWT |
| Registration | Unire in Auth | Stessi dati utente, stesso hashing, Bloom Filter di Auth |
| Auth | Resta, assorbe Registration | Unico emittente JWT e unico owner di Redis |
| Collection | Separato | Catalogo, collezione e reward con logica propria |
| Team | Separato | Validazione del mazzo, dipende da Collection |
| Encounter | Separato | Motore di battaglia, la logica più complessa |
| History | Separato | Registro immutabile, unibile a Encounter ma sconsigliato |
| DB Manager | Separato | Unico accesso ai dati (decisione 2) |

### Opzione A: tenere gli 8 servizi attuali

**Pro**

- Allineata alle bozze già prodotte (rotte API, diagramma) e alle user story.
- Separazione netta delle responsabilità, facile da testare in isolamento.
- Più servizi piccoli permettono di distribuire il lavoro tra i 4 membri.

**Contro**

- Molto codice ripetuto (Dockerfile, `secure.py`, `openapi.yaml`, CI) per otto servizi più lo stub.
- Registrazione come saga distribuita senza compensazioni.
- Catene di chiamate lunghe e più punti di guasto.
- Servizi molto piccoli (History) con overhead alto per poca logica.

### Opzione B: unire solo Auth e Registration (7 servizi)

**Pro**

- Elimina la saga più delicata e concentra scrypt e hashing in un solo posto.
- Un servizio e un set di test di meno, con Auth owner naturale del database `users`.
- Il resto delle bozze e delle rotte resta valido.

**Contro**

- Le rotte pubbliche `/api/auth/register`, `/register-with-starter` e `/check-username` sono già sotto `/api/auth/` in `bozza-rotte-api.md`, quindi il contratto verso il frontend non cambia: vanno aggiornati solo i diagrammi e l'assegnazione interna del servizio.
- Auth diventa più grande e con due responsabilità: registrazione e sessioni.
- I component test su almeno 3 servizi interni restano ampiamente fattibili: restano 5 servizi interni eleggibili (Auth, Collection, Team, Encounter e History).

### Opzione C (alternativa diversa): cinque servizi per dominio

Identità (Auth + Registration), Gioco (Collection + Team), Battaglia (Encounter + History), DB Manager e Gateway.

**Pro**

- Poca duplicazione: 5 Dockerfile, 5 pipeline di build, meno chiamate tra servizi.
- Confini coerenti con i bounded context del dominio.
- Più tempo per testing, sicurezza e report.

**Contro**

- Unire Encounter e History mescola stato attivo e registro immutabile, con requisiti diversi.
- Servizi grandi e meno testabili in isolamento; le user story vanno ridistribuite.
- Meno servizi interni da usare come esempio nei component test e nel report sugli smell.

## 4. Quanti database: uno condiviso o uno per microservizio?

**Scelta consigliata: un database per microservizio, tutti gestiti da DB Manager.** Con Auth e Registration uniti sono cinque: `users` (Auth), `collections`, `teams`, `encounters` e `history`. Il Gateway non ha dati e Redis resta di Auth. Un database condiviso lascerebbe lo schema accoppiato anche con DB Manager davanti, e la separazione sarebbe solo formale. Tra database diversi si conservano solo ID (`user_id`, `card_id`), mai foreign key: i controlli incrociati passano da chiamate tra servizi, come già succede per il possesso delle carte.

### Opzione A: un solo database condiviso

**Pro**

- Semplice: un volume, un backup, una chiave di cifratura.
- Join e transazioni tra domini possibili.
- Seeder unico e meno configurazione.

**Contro**

- Schema condiviso e quindi accoppiato: modificare una tabella può toccare tutti i servizi.
- Lo smell Shared persistence resta risolto solo sugli accessi, non sui dati.
- Un solo punto di rottura per tutti i dati.
- Difficile dare permessi distinti per servizio e ripristinare un solo dominio.

### Opzione B: un database per microservizio

**Pro**

- Schemi indipendenti e confini reali tra i domini.
- Un guasto o una migrazione colpisce un solo dominio.
- Credenziali e permessi separati per servizio dietro DB Manager.
- Costo di setup basso: con SQLite un file `.db` per database (che in `WAL` mode riduce anche la contesa sui lock in scrittura sotto Locust rispetto a un file unico), con Postgres un server con più database.

**Contro**

- Niente join né transazioni tra domini: servono chiamate tra servizi e, a volte, compensazioni.
- Più file o volumi da cifrare, salvare e inizializzare.
- Il seeder deve popolare più database (catalogo in `collections`, template degli scontri in `encounters`).

### Opzione C (alternativa diversa): persistenza poliglotta

SQL per utenti, catalogo, collezioni e storico, e un key-value o document store per lo stato degli scontri attivi.

**Pro**

- Lo stato di battaglia ad ogni turno (US-25) è un dato effimero e frequente: un key-value è più veloce e adatto di una tabella SQL.
- Un TTL scarta in automatico gli scontri abbandonati.
- Mostra consapevolezza architetturale nel report.

**Contro**

- Un secondo motore di dati significa più container, più secrets e più TLS da configurare.
- Redis oggi è di proprietà esclusiva di Auth: servirebbe una seconda istanza dedicata a Encounter.
- Più complessità per un carico che nel progetto è piccolo.
- Cifratura at-rest e backup vanno gestiti in modo diverso per ciascun motore.

## 5. Quale motore di database dietro DB Manager: SQLite o PostgreSQL?

**Scelta consigliata: SQLite (5 file `.db` separati in modalità `WAL`).** Con un solo container (`db-manager`) e la cifratura applicativa via Fernet, SQLite azzera la complessità infrastrutturale (nessun container Postgres aggiuntivo, nessun certificato TLS verso il DB, backup e volume unici su `/app/data`). Con 5 file distinti e `PRAGMA journal_mode=WAL`, la contesa sui lock in scrittura resta bassa anche sotto Locust.

### Opzione A: SQLite (un file `.db` per dominio in `WAL` mode)

**Pro**

- Zero container extra in `compose.yaml` e nessun certificato TLS interno aggiuntivo da generare/montare.
- Un file per dominio (`users.db`, `collections.db`, `teams.db`, `encounters.db`, `history.db`) riduce i lock in scrittura rispetto a un unico DB.
- Test unitari e di integrazione immediati su `tmp_path` senza dipendenze esterne.

**Contro**

- Scritture concorrenti sullo stesso file restano serializzate (mitigato da `WAL` e dalla separazione in 5 file).
- Meno adatto a scalare su più repliche di `db-manager` (non richiesto dal progetto).

### Opzione B: PostgreSQL in un container dedicato

**Pro**

- Concorrenza avanzata, permessi nativi per ruolo/database e tipi di dato più ricchi.
- Nessun rischio di `database is locked` sotto carico elevato.

**Contro**

- Un container in più in `compose.yaml` da configurare con TLS, `USER` non-root, healthcheck e Docker Secrets per le credenziali.
- Più tempo di setup, manutenzione e memoria occupata in CI rispetto al guadagno reale per il carico del progetto.

## Riepilogo

| Decisione | Scelta consigliata (analisi iniziale) | Alternative | Impatto su test e consegna | Decisione del gruppo |
| --- | --- | --- | --- | --- |
| 1. Framework | Flask (+ Gunicorn TLS su Gateway/DB Manager) | FastAPI, Go | Pydantic `extra="forbid"`, `openapi.yaml` dal codice, `BackgroundTasks` e worker ASGI sotto Locust | **FastAPI + Gunicorn (`UvicornWorker` TLS)** |
| 2. DB Manager | Tenerlo (con `requests.Session()` e auth interna) | Eliminarlo, libreria condivisa | *Shared persistence* risolto via **Database-per-Service**; zero hop extra su persistenza; cifratura `Fernet` via `common/encryption.py` | **Eliminato** (ogni servizio ha il proprio DB dedicato) |
| 3. Microservizi | Unire Auth e Registration (7 servizi) | 8 servizi, 5 per dominio | **4 servizi interni** eleggibili per Bruno (`auth`, `game-core`, `battle`, `log-service`, $\ge 3$ richiesti); documentazione aggiornata | **5 microservizi**: `api-gtw`, `auth`, `game-core`, `battle`, `log-service` (escluso frontend) |
| 4. Database | Uno per microservizio, gestiti da DB Manager | Uno condiviso, poliglotta | Isolamento reale degli schemi; zero volumi condivisi; revoca JWT su tabella SQLite in `auth` (**no Redis**) | **Database-per-Service dedicato** (nessun DB condiviso, eliminato Redis) |
| 5. Motore DB | SQLite (5 file `.db` in `WAL` mode) | PostgreSQL | 3 SQLite `WAL` (`auth.db`, `game_core.db`, `battle.db`) + 1 container `postgres-logs` (PostgreSQL 16 TLS) per `log-service` | **SQLite (`WAL`)** per `auth`, `game-core`, `battle`; **PostgreSQL TLS** per `log-service` |

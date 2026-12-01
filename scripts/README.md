# Script `make-secrets.sh`

Lo script [`make-secrets.sh`](make-secrets.sh) genera localmente tutti i certificati TLS e i segreti crittografici necessari per avviare i microservizi e i relativi database in ambiente locale o in CI.

Tutti i file generati vengono salvati nella directory `secrets/` della root del progetto, esclusa dal versioning tramite [`.gitignore`](../.gitignore) (viene tracciato soltanto `secrets/.gitkeep`), così da evitare di committare chiavi private o credenziali su Git.

## Utilizzo

Dalla root del repository (o da qualsiasi percorso):

```sh
sh scripts/make-secrets.sh
```

Lo script può essere eseguito più volte per rigenerare certificati e chiavi. Attenzione: rigenerare `data_key` o `jwt_private.pem` invalida rispettivamente i dati già cifrati nei database e i token JWT già emessi.

## File generati in `secrets/`

### 1. Certificati TLS per i servizi
Per ognuno dei 7 componenti (`api-gtw`, `auth`, `game-core`, `battle`, `log-service`, `postgres-logs`, `service-stub`), lo script genera una chiave privata e un certificato X.509 self-signed (RSA 2048-bit, validità 365 giorni):

- `<servizio>.key`: chiave privata TLS senza passphrase (`-nodes`)
- `<servizio>.crt`: certificato pubblico con `CN=<servizio>` ed estensione SAN:
  `subjectAltName=DNS:<servizio>,DNS:localhost,IP:127.0.0.1`

L'estensione SAN permette la verifica TLS sia tramite hostname interno Docker Compose (`https://<servizio>:5005`) sia da host locale (`https://localhost:5005` o `127.0.0.1`).

### 2. Trust store condiviso
- `ca-bundle.pem`: concatenazione di tutti i file `.crt` generati (`cat secrets/*.crt > secrets/ca-bundle.pem`), usato dai client HTTPS interni (es. `httpx`, healthcheck Python) e da PostgreSQL per verificare i certificati degli altri servizi.

### 3. Coppia di chiavi RSA per JWT (`RS256`)
- `jwt_private.pem`: chiave privata RSA 2048-bit, montata **solo** dal microservizio `auth` per firmare i token JWT.
- `jwt_public.pem`: chiave pubblica RSA estratta da `jwt_private.pem`, montata da `api-gtw` e dai microservizi interni per verificare i token in modo decentralizzato.

### 4. Chiavi applicative e credenziali DB
- `data_key`: chiave simmetrica casuale da 32 byte codificata in base64 URL-safe (44 caratteri), usata con `cryptography.fernet.Fernet` per cifrare at-rest i dati sensibili nei database dei servizi stateful.
- `postgres_password`: password casuale esadecimale da 48 caratteri per l'istanza PostgreSQL `postgres-logs` usata da `log-service`.

## Permessi per container non-root

Al termine della generazione, lo script esegue:

```sh
chmod 644 secrets/*
```

Questo garantisce che i file montati come Docker Secrets in `/run/secrets/*` siano leggibili dai processi eseguiti in user mode non-root nei container (`USER app` con `uid 10001` e `USER postgres`).

## Verifica rapida

Controllare i file generati e i permessi:

```sh
ls -la secrets/
```

Verificare soggetto ed estensione SAN di un certificato (es. `api-gtw`):

```sh
openssl x509 -in secrets/api-gtw.crt -noout -subject -ext subjectAltName
```

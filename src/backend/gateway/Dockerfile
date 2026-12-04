FROM python:3.12.8-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=10001:10001 app ./app

# [PLACEHOLDER:SECRETS_MOUNT]
# I certificati TLS (ca.crt, gateway.crt, gateway.key) e la chiave pubblica JWT (jwt_public.pem)
# saranno generati da scripts/generate_secrets.py e montati in sola lettura da compose.yaml
# su /app/secrets/. Creiamo la directory con permessi non-root come mount point.
RUN mkdir -p /app/secrets && chown 10001:10001 /app/secrets

USER appuser

EXPOSE 8443

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8443", "--ssl-certfile", "secrets/gateway.crt", "--ssl-keyfile", "secrets/gateway.key"]

FROM python:3.12.8-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Upgrade Debian base packages to patch OS CVEs before creating the non-root app user.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=10001:10001 app/ ./app/
RUN mkdir -p /app/secrets && chown -R appuser:appuser /app

USER appuser

EXPOSE 8443

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8443} --ssl-certfile ${TLS_CERT_PATH:-/app/secrets/gateway.crt} --ssl-keyfile ${TLS_KEY_PATH:-/app/secrets/gateway.key}"]

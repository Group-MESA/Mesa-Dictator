FROM python:3.12-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8001 \
    SQLITE_PATH=/app/db/registration.db \
    REDIS_URL=redis://registration-redis:6379/0 \
    TLS_CERT_PATH=/app/secrets/registration.crt \
    TLS_KEY_PATH=/app/secrets/registration.key

RUN apk update \
    && apk upgrade --no-cache \
    && addgroup -g 10001 -S appuser \
    && adduser -u 10001 -S -G appuser appuser

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --upgrade "pip>=26.2.0" "setuptools>=83.0.0" \
    && pip install --no-cache-dir -r requirements.txt \
    && pip uninstall -y pip setuptools

RUN mkdir -p /app/db /app/secrets \
    && chown -R appuser:appuser /app

COPY --chown=appuser:appuser ./app ./app

USER appuser

EXPOSE 8001

HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, ssl, urllib.request; port = os.getenv('PORT', '8001'); ca = os.getenv('CA_CERT_PATH', '/app/secrets/ca.crt'); ctx = ssl.create_default_context(cafile=ca) if os.path.isfile(ca) else ssl._create_unverified_context(); urllib.request.urlopen(f'https://localhost:{port}/health', context=ctx, timeout=3)"]

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-8001}\" --loop uvloop --http httptools --no-access-log --ssl-certfile \"${TLS_CERT_PATH:-/app/secrets/registration.crt}\" --ssl-keyfile \"${TLS_KEY_PATH:-/app/secrets/registration.key}\""]

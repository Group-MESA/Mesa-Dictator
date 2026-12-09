FROM python:3.12.8-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8002 \
    REDIS_URL=redis://login-redis:6379/0 \
    REGISTRATION_URL=https://registration:8001 \
    CA_CERT_PATH=/app/secrets/ca.crt \
    JWT_PRIVATE_KEY_PATH=/app/secrets/jwt_private.pem \
    JWT_PUBLIC_KEY_PATH=/app/secrets/jwt_public.pem \
    JWT_TTL_SECONDS=1800 \
    TLS_CERT_PATH=/app/secrets/login.crt \
    TLS_KEY_PATH=/app/secrets/login.key

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

RUN mkdir -p /app/secrets \
    && chown -R appuser:appuser /app

COPY --chown=appuser:appuser ./app ./app

USER appuser

EXPOSE 8002

HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, ssl, urllib.request; port = os.getenv('PORT', '8002'); ca = os.getenv('CA_CERT_PATH', '/app/secrets/ca.crt'); ctx = ssl.create_default_context(cafile=ca) if os.path.isfile(ca) else ssl._create_unverified_context(); urllib.request.urlopen(f'https://localhost:{port}/health', context=ctx, timeout=3)"]

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-8002}\" --ssl-certfile \"${TLS_CERT_PATH:-/app/secrets/login.crt}\" --ssl-keyfile \"${TLS_KEY_PATH:-/app/secrets/login.key}\""]

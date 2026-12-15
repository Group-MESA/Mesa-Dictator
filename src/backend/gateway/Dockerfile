FROM python:3.12-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Patch base packages and create a non-root user.
RUN apk update \
    && apk upgrade --no-cache \
    && addgroup -g 10001 -S appuser \
    && adduser -u 10001 -S -G appuser appuser

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --upgrade "pip>=26.2.0" "setuptools>=83.0.0" \
    && pip install --no-cache-dir -r requirements.txt \
    && pip uninstall -y pip setuptools

COPY --chown=10001:10001 app/ ./app/
RUN mkdir -p /app/secrets && chown -R appuser:appuser /app

USER appuser

EXPOSE 8443

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8443} --loop uvloop --http httptools --backlog 4096 --no-access-log --ssl-certfile ${TLS_CERT_PATH:-/app/secrets/gateway.crt} --ssl-keyfile ${TLS_KEY_PATH:-/app/secrets/gateway.key}"]

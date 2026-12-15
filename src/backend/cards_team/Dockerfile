FROM python:3.12-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Patch base OS packages and create the non-root user.
RUN apk update \
    && apk upgrade --no-cache \
    && addgroup -g 10001 -S appuser \
    && adduser -u 10001 -S -G appuser appuser

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --upgrade "pip>=26.2.0" "setuptools>=83.0.0" \
    && pip install --no-cache-dir -r requirements.txt \
    && pip uninstall -y pip setuptools

COPY app/ ./app/
RUN mkdir -p /app/db /app/avatars /app/cards /app/secrets \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8003

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8003} --loop uvloop --http httptools --no-access-log --ssl-certfile ${TLS_CERT_PATH:-/app/secrets/cards_team.crt} --ssl-keyfile ${TLS_KEY_PATH:-/app/secrets/cards_team.key}"]

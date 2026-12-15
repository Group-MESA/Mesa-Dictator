# Standalone Dockerfile for the SvelteKit 5 frontend (runs outside backend compose).
FROM node:22-alpine

# Upgrade base Alpine packages and create non-root user matching backend containers.
RUN apk update \
    && apk upgrade --no-cache \
    && addgroup -g 10001 -S appuser \
    && adduser -u 10001 -S -G appuser appuser

WORKDIR /app

# Install dependencies and add the musl rolldown binary needed by Vite on Alpine.
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund \
    && arch="$(uname -m)" \
    && case "${arch}" in \
        x86_64) npm_arch="x64" ;; \
        aarch64) npm_arch="arm64" ;; \
        *) echo "Unsupported architecture: ${arch}" >&2; exit 1 ;; \
    esac \
    && npm install --no-save --force --no-audit --no-fund "@rolldown/binding-linux-${npm_arch}-musl@1.2.14"

ARG PUBLIC_API_BASE_URL=https://localhost:8443/api/v1
ENV PUBLIC_API_BASE_URL=${PUBLIC_API_BASE_URL}

COPY . .
RUN npx svelte-kit sync \
    && npm run build \
    && rm -rf /usr/local/lib/node_modules/npm /usr/local/bin/npm /usr/local/bin/npx /usr/local/lib/node_modules/corepack /usr/local/bin/corepack \
    && chown -R appuser:appuser /app

USER appuser

ENV NODE_ENV=production \
    HOST=0.0.0.0 \
    PORT=4173

EXPOSE 4173

# Healthcheck supports both HTTPS (when FRONTEND_TLS_CERT is mounted) and HTTP fallback.
HEALTHCHECK --interval=10s --timeout=5s --retries=5 --start-period=10s \
    CMD node -e "const fs = require('node:fs'); const https = require('node:https'); const http = require('node:http'); const useTls = process.env.FRONTEND_TLS_CERT && fs.existsSync(process.env.FRONTEND_TLS_CERT); const mod = useTls ? https : http; const req = mod.request({ hostname: '127.0.0.1', port: 4173, path: '/', rejectUnauthorized: false }, res => process.exit(res.statusCode < 500 ? 0 : 1)); req.on('error', () => process.exit(1)); req.end();"

CMD ["./node_modules/.bin/vite", "preview", "--host", "0.0.0.0", "--port", "4173"]

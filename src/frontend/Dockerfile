# Standalone Dockerfile for the SvelteKit frontend (runs outside backend compose).
FROM node:22.11.0-alpine

# Non-root user matching backend containers.
RUN addgroup -g 10001 -S appuser \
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

COPY . .
RUN npx svelte-kit sync \
    && npm run build \
    && chown -R appuser:appuser /app

USER appuser

ENV NODE_ENV=production \
    HOST=0.0.0.0 \
    PORT=4173

EXPOSE 4173

HEALTHCHECK --interval=10s --timeout=5s --retries=5 --start-period=10s \
    CMD node -e "fetch('http://127.0.0.1:4173/').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"

CMD ["./node_modules/.bin/vite", "preview", "--host", "0.0.0.0", "--port", "4173"]

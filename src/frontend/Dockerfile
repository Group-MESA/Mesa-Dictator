# Standalone Dockerfile for the Monster Tamers SvelteKit frontend.
# Runs outside the backend Docker Compose network and serves the UI on port 4173.
FROM node:22.11.0-alpine

# Create the dedicated non-root application group and user (UID/GID 10001).
RUN addgroup -g 10001 -S appuser \
    && adduser -u 10001 -S -G appuser appuser

WORKDIR /app

# Install locked npm dependencies and explicitly fetch the musl native rolldown binding
# matching the container CPU architecture (needed on Node 22.11.0-alpine with Vite 8).
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund \
    && arch="$(uname -m)" \
    && case "${arch}" in \
        x86_64) npm_arch="x64" ;; \
        aarch64) npm_arch="arm64" ;; \
        *) echo "Unsupported architecture: ${arch}" >&2; exit 1 ;; \
    esac \
    && npm install --no-save --force --no-audit --no-fund "@rolldown/binding-linux-${npm_arch}-musl@1.2.14"

# Copy frontend source files, sync SvelteKit types, and build the production bundle.
COPY . .
RUN npx svelte-kit sync \
    && npm run build \
    && chown -R appuser:appuser /app

# Drop root privileges before exposing and starting the web server.
USER appuser

ENV NODE_ENV=production \
    HOST=0.0.0.0 \
    PORT=4173

EXPOSE 4173

# Healthcheck verifies the standalone frontend responds on port 4173.
HEALTHCHECK --interval=10s --timeout=5s --retries=5 --start-period=10s \
    CMD node -e "fetch('http://127.0.0.1:4173/').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"

# Serve the built application cleanly without wrapping through npm.
CMD ["./node_modules/.bin/vite", "preview", "--host", "0.0.0.0", "--port", "4173"]

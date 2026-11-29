# syntax=docker/dockerfile:1
# SIA server image (DEPLOYMENT_READINESS_PLAN §3.2).
# Stage 1 builds the dashboard; stage 2 installs the app and serves
# API + WebSocket + built assets on $PORT (default 8080).
#
# The container has no Docker daemon: runs execute via the local sandbox.
# Set SIA_SANDBOX_MODE=local (baked in as default below) and provide
# SIA_DATABASE_URL + provider keys through the environment.

FROM node:20-alpine AS webbuild
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ .
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080 \
    SIA_SANDBOX_MODE=local
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir .

COPY server/ ./server/
COPY config/ ./config/
COPY skills/ ./skills/
COPY scripts/ ./scripts/
COPY --from=webbuild /web/dist ./web/dist

EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=10 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:'+__import__('os').environ.get('PORT','8080')+'/healthz',timeout=4)"

CMD ["sh", "-c", "uvicorn server.main:app --host 0.0.0.0 --port ${PORT:-8080}"]

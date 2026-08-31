# Stage 1: Build frontend
FROM node:22-alpine AS frontend-build
ARG BUILD_VERSION=dev
ARG BUILD_COMMIT=unknown
WORKDIR /app/frontend
# node:22-alpine ships npm 10, which cannot represent this dependency graph:
# pkijs pins @noble/hashes@1.4.0 while jsdom (via @exodus/bytes) needs
# ^1.8.0 || ^2.0.0, and npm 10 hoists one copy then rejects its own lockfile —
# `npm ci` fails even immediately after `npm install`. npm 11 nests them
# correctly, so pin it rather than downgrade a dependency to suit the installer.
RUN npm i -g npm@11
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN VITE_APP_VERSION=$BUILD_VERSION VITE_APP_COMMIT=$BUILD_COMMIT npm run build

# Stage 2: Python backend + bundled frontend
FROM python:3.12-slim AS runtime

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

COPY backend/pyproject.toml backend/uv.lock* ./
RUN uv sync --frozen --no-dev 2>/dev/null || uv sync --no-dev

COPY backend/src/ ./src/
COPY backend/certs/ ./certs/

COPY --from=frontend-build /app/frontend/dist/ ./src/ksefcio/static/

ENV KSEFCIO_DB_PATH=/data/ksefcio.db
EXPOSE 8000
VOLUME ["/data"]

CMD ["uv", "run", "uvicorn", "ksefcio.main:app", "--host", "0.0.0.0", "--port", "8000"]

# Stage 1: Build frontend
FROM node:24-alpine AS frontend-build
ARG BUILD_VERSION=dev
ARG BUILD_COMMIT=unknown
WORKDIR /app/frontend
# node:24 rather than 22 for npm 11: npm 10 cannot represent this dependency
# graph — pkijs pins @noble/hashes@1.4.0 while jsdom (via @exodus/bytes) needs
# ^1.8.0 || ^2.0.0 — and rejects the lockfile it generates itself, so `npm ci`
# fails even immediately after `npm install`. This stage only emits static
# files, so the Node version has no runtime footprint.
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

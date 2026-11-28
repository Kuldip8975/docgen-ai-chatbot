# ── 1. build the React app ────────────────────────────────────────────────
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ── 2. Python API + worker image ─────────────────────────────────────────
FROM python:3.11-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app/backend

# LibreOffice (headless) renders DOCX/PPTX/XLSX to PDF exactly; extra fonts keep layouts faithful
RUN apt-get update && apt-get install -y --no-install-recommends \
        libreoffice-writer libreoffice-impress libreoffice-calc \
        fonts-dejavu fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 1000 docgen
COPY backend/requirements.txt ./
RUN pip install -r requirements.txt

COPY backend/ ./
COPY samples/ /app/samples/
COPY --from=web /web/dist /app/frontend/dist

RUN mkdir -p /data/files && chown -R docgen:docgen /data /app
USER docgen
ENV FILE_STORAGE_DIR=/data/files

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/api/health')"
# API by default; the worker service overrides the command (see docker-compose.yml).
# Cloud hosts (Railway, Render, Hugging Face...) pass the port in $PORT; WEB_CONCURRENCY sets the process count.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers ${WEB_CONCURRENCY:-2} --proxy-headers"]

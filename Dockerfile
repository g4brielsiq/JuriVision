# ==============================================================================
# JuriVision — Dockerfile Multi-Stage Unificado (Render / Produção)
# ==============================================================================
# Stage 1: Build estático de produção do Front-end (Vite)
FROM node:20-alpine AS frontend-builder
WORKDIR /build/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: Runtime Python FastAPI servindo API REST + Bundle Estático SPA (non-root)
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    SERVE_FRONTEND_STATIC=true \
    FREE_PLAN_PDF_LIMIT=3 \
    PORT=8000

RUN addgroup --system appgroup && adduser --system --ingroup appgroup --no-create-home appuser

WORKDIR /app

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r ./backend/requirements.txt

COPY --chown=appuser:appgroup backend/ ./backend/
COPY --chown=appuser:appgroup ai_engine/ ./ai_engine/
COPY --chown=appuser:appgroup scripts/ ./scripts/
COPY --chown=appuser:appgroup --from=frontend-builder /build/frontend/dist ./frontend/dist

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"8000\")}/health')"

CMD ["sh", "-c", "uvicorn app.main:app --app-dir /app/backend --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --timeout-keep-alive 30 --proxy-headers --forwarded-allow-ips='*'"]

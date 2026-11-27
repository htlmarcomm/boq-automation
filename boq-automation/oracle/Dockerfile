# The whole BOQ website in one image: the React frontend is built here and served by the FastAPI
# backend, exactly as "Start website.bat" serves it on the PC. Builds on ARM (Oracle's free Ampere
# servers) and x86. Build context is the boq-automation folder (see docker-compose.yml).

# ---- 1. Frontend ----
FROM node:20-slim AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- 2. Backend + built frontend ----
# Same Python version as the PC's backend\.venv.
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
# libgomp1: OpenMP runtime needed by faiss and scikit-learn.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/backend
COPY backend/requirements.txt ./
RUN pip install -r requirements.txt
COPY backend/ ./
# The engineers' mapping logic is read from /app/mapping_logic.md (next to the backend folder).
COPY mapping_logic.md /app/mapping_logic.md
# app/main.py serves the frontend from /app/frontend/dist.
COPY --from=frontend /src/dist /app/frontend/dist

# /app/backend/data holds boq.db and storage/; on the server it is /srv/boq/data (a bind mount).
RUN useradd --uid 1000 --create-home boq && mkdir -p data && chown boq:boq data
USER boq
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

# A single process, like on the PC: the job queue and the sign-in rate limiter live in memory.
# --proxy-headers: the real visitor address comes from Caddy (used by the sign-in rate limiter).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-graceful-shutdown", "20"]

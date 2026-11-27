# One image for the whole website: the React frontend is built here and served by the FastAPI backend.
# Builds on x86 and on ARM (Oracle Cloud's free Ampere A1 servers).

# --- Frontend build ---
FROM node:20-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- Backend ---
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
# libgomp: OpenMP runtime used by faiss and scikit-learn.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/backend
COPY backend/requirements.txt ./
RUN pip install -r requirements.txt
COPY backend/ ./
# app/main.py serves the built frontend from ../frontend/dist.
COPY --from=frontend /src/frontend/dist /app/frontend/dist

# Database, uploads, exports and Item Master files live here; mount it as a volume.
RUN useradd --create-home --uid 1000 boq && mkdir -p /app/backend/data && chown -R boq:boq /app/backend/data
USER boq
VOLUME /app/backend/data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

# One process: the sign-in rate limiter and the job queue live in memory.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]

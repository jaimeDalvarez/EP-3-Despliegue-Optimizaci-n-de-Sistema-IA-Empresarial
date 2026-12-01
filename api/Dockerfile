# API de recomendaciones ShopFast
# Build (desde la raíz del repo): docker build -f api/Dockerfile -t shopfast-api .
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY api/requirements.txt api/requirements.txt
RUN pip install -r api/requirements.txt

COPY shopfast/ shopfast/
COPY api/ api/

# Usuario sin privilegios (no root)
RUN useradd --uid 10001 --create-home app && mkdir -p /data && chown app /data
USER 10001

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=4)"

# 2 procesos por defecto (t3.medium tiene 2 vCPU). Caché, rate limit y métricas son por proceso.
ENV UVICORN_WORKERS=2
CMD uvicorn api.main:app --host 0.0.0.0 --port 8000 --workers ${UVICORN_WORKERS} --proxy-headers --forwarded-allow-ips "*"

# Worker que consume RabbitMQ y persiste eventos/predicciones
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN pip install pika==1.3.2

COPY shopfast/__init__.py shopfast/messaging.py shopfast/
COPY worker/ worker/

RUN useradd --uid 10001 --create-home app && mkdir -p /data && chown app /data
USER 10001

CMD ["python", "worker/worker.py"]

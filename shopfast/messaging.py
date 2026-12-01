"""
Mensajería asíncrona con RabbitMQ (exchange de tipo topic).

  exchange  shopfast (topic, durable)
    ├─ evento.interaccion   → cola q.interacciones   (clics, carritos y compras de la tienda)
    └─ prediccion.servida   → cola q.predicciones    (auditoría de cada recomendación entregada)
  exchange  shopfast.dlx → cola q.dead                (mensajes que el worker no pudo procesar)

La API publica y responde de inmediato; el worker consume a su ritmo. Si
RabbitMQ no está disponible la API sigue recomendando (degradación controlada)
y lo informa en /health.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone

log = logging.getLogger("shopfast.messaging")

EXCHANGE = "shopfast"
DLX = "shopfast.dlx"
COLAS = {"q.interacciones": "evento.#", "q.predicciones": "prediccion.#"}


def declarar_topologia(channel):
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="topic", durable=True)
    channel.exchange_declare(exchange=DLX, exchange_type="fanout", durable=True)
    channel.queue_declare(queue="q.dead", durable=True)
    channel.queue_bind(queue="q.dead", exchange=DLX)
    for cola, patron in COLAS.items():
        channel.queue_declare(queue=cola, durable=True, arguments={"x-dead-letter-exchange": DLX})
        channel.queue_bind(queue=cola, exchange=EXCHANGE, routing_key=patron)


class RabbitPublisher:
    def __init__(self, url: str):
        self.url = url
        self._lock = threading.Lock()
        self._conn = None
        self._ch = None

    def _conectar(self):
        import pika

        params = pika.URLParameters(self.url)
        params.socket_timeout = 3
        params.blocked_connection_timeout = 3
        self._conn = pika.BlockingConnection(params)
        self._ch = self._conn.channel()
        self._ch.confirm_delivery()  # el broker confirma cada mensaje
        declarar_topologia(self._ch)

    def publicar(self, routing_key: str, payload: dict) -> bool:
        import pika

        payload = {**payload, "emitido_en": datetime.now(timezone.utc).isoformat()}
        body = json.dumps(payload, ensure_ascii=False).encode()
        props = pika.BasicProperties(content_type="application/json", delivery_mode=2)  # persistente
        with self._lock:  # pika no es thread-safe
            for intento in range(2):
                try:
                    if self._conn is None or self._conn.is_closed:
                        self._conectar()
                    self._ch.basic_publish(EXCHANGE, routing_key, body, props, mandatory=False)
                    return True
                except Exception as e:  # reconecta una vez y luego se rinde
                    log.warning("RabbitMQ no disponible (intento %s): %s", intento + 1, e)
                    self._conn = None
            return False

    def disponible(self) -> bool:
        with self._lock:
            try:
                if self._conn is None or self._conn.is_closed:
                    self._conectar()
                return True
            except Exception:
                self._conn = None
                return False


class NullPublisher:
    """Se usa cuando no hay RABBITMQ_URL (desarrollo) o en pruebas."""

    def __init__(self):
        self.mensajes: list[tuple[str, dict]] = []

    def publicar(self, routing_key: str, payload: dict) -> bool:
        self.mensajes.append((routing_key, payload))
        return True

    def disponible(self) -> bool:
        return False

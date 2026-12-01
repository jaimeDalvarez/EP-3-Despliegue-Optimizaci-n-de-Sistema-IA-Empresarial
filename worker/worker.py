"""
Worker de ShopFast: consume RabbitMQ y persiste en SQLite.

  q.interacciones → tabla eventos       (nuevas interacciones de la tienda; insumo
                                          para el próximo reentrenamiento)
  q.predicciones  → tabla predicciones   (auditoría: qué se recomendó, a quién y en cuánto tiempo)

Confirmación manual (ack) solo después de guardar. Si un mensaje está mal
formado se rechaza sin reencolar y RabbitMQ lo envía a la cola q.dead (DLX).
"""
import json
import logging
import os
import sqlite3
import sys
import time
from pathlib import Path

import pika

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shopfast.messaging import declarar_topologia  # noqa: E402

logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("shopfast.worker")

RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/%2F")
DB = os.getenv("EVENTS_DB", "/data/shopfast_events.db")


def abrir_db():
    Path(DB).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.execute("PRAGMA journal_mode=WAL")  # la API lee mientras el worker escribe
    con.executescript("""
        CREATE TABLE IF NOT EXISTS eventos(
            id INTEGER PRIMARY KEY AUTOINCREMENT, recibido_en TEXT DEFAULT (datetime('now')),
            emitido_en TEXT, user_id TEXT, product_id TEXT, interaction_type TEXT, rating REAL);
        CREATE TABLE IF NOT EXISTS predicciones(
            id INTEGER PRIMARY KEY AUTOINCREMENT, recibido_en TEXT DEFAULT (datetime('now')),
            emitido_en TEXT, user_id TEXT, n INTEGER, latencia_ms REAL, cache INTEGER,
            top1 TEXT, prob_conversion_top1 REAL);
    """)
    con.commit()
    return con


def procesar(con, cola: str, msg: dict):
    if cola == "q.interacciones":
        for campo in ("user_id", "product_id", "interaction_type"):
            if campo not in msg:
                raise ValueError(f"falta {campo}")
        con.execute("INSERT INTO eventos(emitido_en,user_id,product_id,interaction_type,rating) VALUES (?,?,?,?,?)",
                    (msg.get("emitido_en"), msg["user_id"], msg["product_id"], msg["interaction_type"], msg.get("rating")))
    else:
        con.execute("INSERT INTO predicciones(emitido_en,user_id,n,latencia_ms,cache,top1,prob_conversion_top1) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (msg.get("emitido_en"), msg["user_id"], msg.get("n"), msg.get("latencia_ms"),
                     int(bool(msg.get("cache"))), msg.get("top1"), msg.get("prob_conversion_top1")))
    con.commit()


def main():
    con = abrir_db()
    while True:  # reconexión con espera si RabbitMQ aún no levanta
        try:
            conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
            ch = conn.channel()
            declarar_topologia(ch)
            ch.basic_qos(prefetch_count=50)

            def callback_para(cola):
                def cb(channel, method, props, body):
                    try:
                        procesar(con, cola, json.loads(body))
                        channel.basic_ack(method.delivery_tag)
                    except (ValueError, KeyError, json.JSONDecodeError) as e:
                        log.warning("Mensaje inválido en %s → DLQ: %s", cola, e)
                        channel.basic_nack(method.delivery_tag, requeue=False)
                return cb

            for cola in ("q.interacciones", "q.predicciones"):
                ch.basic_consume(queue=cola, on_message_callback=callback_para(cola))
            log.info("Worker escuchando q.interacciones y q.predicciones (DB=%s)", DB)
            ch.start_consuming()
        except pika.exceptions.AMQPConnectionError as e:
            log.warning("RabbitMQ no disponible (%s). Reintento en 5 s...", e)
            time.sleep(5)


if __name__ == "__main__":
    main()

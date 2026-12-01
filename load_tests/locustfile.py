"""
Prueba de carga de la API de ShopFast con Locust.

Mezcla de tráfico realista: 70 % recomendaciones (con y sin filtros),
15 % puntuación de pares, 15 % eventos de interacción.

Ejecutar (desde la raíz del repo):
    export SHOPFAST_API_KEY=<clave>
    locust -f load_tests/locustfile.py --host https://api.<IP>.sslip.io \
           --headless -u 50 -r 5 -t 5m --csv docs/evidencias/locust --html docs/evidencias/locust.html
    python load_tests/resumen.py docs/evidencias/locust_stats.csv
"""
import os
import random

from locust import HttpUser, between, task

API_KEY = os.getenv("SHOPFAST_API_KEY", "")
CATEGORIAS = ["Audio y Audífonos", "Smartphones y Telefonía", "Gaming y Consolas", "Smart Home y IoT"]
TIPOS = ["view", "view", "click", "click", "add_to_cart", "purchase"]


class ClienteTienda(HttpUser):
    wait_time = between(0.5, 2.0)

    def on_start(self):
        self.client.headers.update({"X-API-Key": API_KEY})
        r = self.client.get("/v1/usuarios/ejemplo", params={"n": 100}, name="/v1/usuarios/ejemplo")
        self.usuarios = r.json().get("usuarios", ["USR_04235"]) if r.ok else ["USR_04235"]
        # Mezcla de clientes con historial y clientes nuevos (cold start)
        self.usuarios += [f"USR_{random.randint(10000, 99999)}" for _ in range(10)]
        self.productos = [f"PROD_{i:04d}" for i in range(1, 2501)]

    @task(14)
    def recomendaciones(self):
        params = {"top_n": 10}
        if random.random() < 0.3:
            params["categoria"] = random.choice(CATEGORIAS)
        if random.random() < 0.2:
            params["precio_max"] = random.choice([100, 300, 800])
        self.client.get(f"/v1/recomendaciones/{random.choice(self.usuarios)}", params=params,
                        name="/v1/recomendaciones/{user_id}")

    @task(3)
    def predicciones(self):
        u = random.choice(self.usuarios[:100])
        items = [{"user_id": u, "product_id": random.choice(self.productos)} for _ in range(5)]
        with self.client.post("/v1/predicciones", json={"items": items}, name="/v1/predicciones",
                              catch_response=True) as r:
            if r.status_code == 404:   # producto inexistente en el catálogo: no es fallo del sistema
                r.success()

    @task(3)
    def evento(self):
        with self.client.post("/v1/eventos", name="/v1/eventos", catch_response=True, json={
            "user_id": random.choice(self.usuarios[:100]),
            "product_id": random.choice(self.productos),
            "interaction_type": random.choice(TIPOS),
        }) as r:
            if r.status_code == 404:
                r.success()

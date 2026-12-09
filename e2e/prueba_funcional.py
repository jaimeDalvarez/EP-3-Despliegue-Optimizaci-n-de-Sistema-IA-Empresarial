"""
Prueba funcional de punta a punta (la ejecuta el pipeline CI en el job "imagenes").

Levanta el sistema real con Docker Compose (RabbitMQ, TensorFlow Serving con el
SavedModel del repositorio, API y worker) y recorre el flujo de negocio como lo haría
la tienda: salud → Top-10 con el modelo real → evento de compra → el worker lo
persiste → estadísticas. Además verifica seguridad (401), validación (422) y, con
PROBAR_FALLBACK=1, que la vitrina no quede vacía si el servidor del modelo cae.

    BASE_URL=http://localhost:8000 SHOPFAST_API_KEY=ci-key python e2e/prueba_funcional.py
"""
from __future__ import annotations

import json
import os
import subprocess  # nosec B404
import sys
import time
import urllib.error
import urllib.request

BASE = os.getenv("BASE_URL", "http://localhost:8000")
CLAVE = os.getenv("SHOPFAST_API_KEY", "ci-key")
resultados: list[tuple[str, bool, str]] = []


def llamar(metodo: str, ruta: str, cuerpo: dict | None = None, clave: str | None = CLAVE):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    req = urllib.request.Request(BASE + ruta, data=datos, method=metodo,
                                 headers={"Content-Type": "application/json", **({"X-API-Key": clave} if clave else {})})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:  # nosec B310
            return r.status, json.loads(r.read()), (time.perf_counter() - t0) * 1000
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}"), (time.perf_counter() - t0) * 1000


def caso(nombre: str, condicion: bool, detalle: str = ""):
    resultados.append((nombre, bool(condicion), detalle))
    print(f"{'✔' if condicion else '✘'} {nombre}  {detalle}")


def esperar_api(segundos: int = 120):
    for _ in range(segundos // 3):
        try:
            st, cuerpo, _ = llamar("GET", "/health", clave=None)
            if st == 200 and cuerpo.get("rabbitmq") == "conectado":
                return cuerpo
        except Exception:  # noqa: BLE001 - la API aún no levanta
            pass
        time.sleep(3)
    sys.exit("La API no quedó disponible a tiempo")


def main():
    salud = esperar_api()
    caso("F-01 Salud: modelo TF Serving y RabbitMQ conectados",
         salud["modelo"].startswith("tfserving") and salud["rabbitmq"] == "conectado", salud["modelo"])

    st, r, ms = llamar("GET", "/v1/recomendaciones/USR_04235?top_n=10")
    recs = r.get("recomendaciones", [])
    caso("F-02 Top-10 con el modelo real", st == 200 and len(recs) == 10, f"{ms:.0f} ms, top1={recs[0]['product_id'] if recs else '-'}")
    caso("F-03 Probabilidades válidas y explicadas",
         all(0 <= x["prob_conversion"] <= 1 and x["motivos"] and x["decision"] for x in recs))
    caso("F-04 Orden por relevancia", [x["relevance_score"] for x in recs] == sorted((x["relevance_score"] for x in recs), reverse=True))

    st, r, _ = llamar("GET", "/v1/recomendaciones/USR_04235?top_n=5&categoria=Gaming%20y%20Consolas&precio_max=300")
    recs_f = r.get("recomendaciones", [])
    caso("F-05 Filtros de negocio (Gaming y Consolas, ≤ USD 300)",
         st == 200 and len(recs_f) == 5 and all(x["categoria"] == "Gaming y Consolas" and x["precio"] <= 300 for x in recs_f),
         f"{len(recs_f)} productos")

    st, _, _ = llamar("GET", "/v1/recomendaciones/USR_04235", clave=None)
    caso("F-06 Seguridad: sin API Key → 401", st == 401)
    st, _, _ = llamar("GET", "/v1/recomendaciones/USR_04235?top_n=500")
    caso("F-07 Validación: top_n fuera de rango → 422", st == 422)

    st, r, _ = llamar("POST", "/v1/eventos", {"user_id": "USR_04235", "product_id": "PROD_0152",
                                              "interaction_type": "purchase", "rating": 5})
    caso("F-08 Evento de compra encolado en RabbitMQ → 202", st == 202, r.get("cola", ""))

    procesado = False
    for _ in range(20):  # el worker consume en segundo plano
        st, r, _ = llamar("GET", "/v1/estadisticas")
        if r.get("eventos_por_tipo", {}).get("purchase", 0) >= 1 and r.get("predicciones_servidas", {}).get("total", 0) >= 1:
            procesado = True
            break
        time.sleep(1)
    caso("F-09 Worker persistió el evento y la auditoría de predicciones", procesado,
         f"eventos={r.get('eventos_por_tipo')} predicciones={r.get('predicciones_servidas', {}).get('total')}")

    if os.getenv("PROBAR_FALLBACK") == "1":  # resiliencia: se detiene el servidor del modelo a mitad de la prueba
        subprocess.run(["docker", "compose", "-p", "shopfast", "stop", "tfserving"], check=True, capture_output=True)  # nosec B603 B607
        st, r, ms = llamar("GET", "/v1/recomendaciones/USR_09999?top_n=10")
        caso("F-10 Modelo caído → vitrina de populares (200, no vacía)",
             st == 200 and r.get("modelo") == "fallback:mas-populares" and len(r.get("recomendaciones", [])) == 10,
             f"{r.get('modelo')} · {ms:.0f} ms")
        subprocess.run(["docker", "compose", "-p", "shopfast", "start", "tfserving"], check=True, capture_output=True)  # nosec B603 B607

    fallidos = [n for n, ok, _ in resultados if not ok]
    print(f"\n{len(resultados) - len(fallidos)}/{len(resultados)} casos funcionales aprobados")
    sys.exit(1 if fallidos else 0)


if __name__ == "__main__":
    main()

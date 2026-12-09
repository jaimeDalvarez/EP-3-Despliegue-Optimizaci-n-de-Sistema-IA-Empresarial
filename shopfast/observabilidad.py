"""
Métricas propias de la API en Amazon CloudWatch (namespace ShopFast/API).

Cada proceso Uvicorn acumula, durante un minuto, las latencias y los códigos de
respuesta, y los publica con PutMetricData:

  * Solicitudes   (Count)          total de solicitudes atendidas
  * Errores5xx    (Count)          respuestas 5xx (para la tasa de error)
  * Errores4xx    (Count)          respuestas 4xx (401, 422, 429...)
  * Latencia      (Milliseconds)   valores crudos (Values/Counts): CloudWatch calcula
                                    p50/p95/p99 combinando todos los procesos
  * Heartbeat     (Count)          1 por proceso y minuto. Si falta, la API está caída:
                                    la alarma de disponibilidad trata la ausencia como falla

Se activa con CW_METRICS=1 (en la EC2 el rol LabRole permite cloudwatch:PutMetricData).
Si CloudWatch falla, solo se registra una advertencia: la API nunca se detiene por esto.
"""
from __future__ import annotations

import logging
import os
import threading
from collections import Counter

log = logging.getLogger("shopfast.observabilidad")

NAMESPACE = "ShopFast/API"
MAX_VALORES = 150  # límite de PutMetricData por dato


def _agrupar(latencias: list[float]) -> tuple[list[float], list[float]]:
    """Redondea a 1 ms y cuenta repeticiones: comprime miles de latencias en pocos pares valor/cantidad."""
    c = Counter(max(1.0, round(x)) for x in latencias)
    valores = sorted(c)
    return valores, [float(c[v]) for v in valores]


class MetricasCloudWatch:
    def __init__(self, cliente=None, dimensiones: dict[str, str] | None = None, intervalo_s: int = 60,
                 region: str | None = None):
        self._cliente = cliente
        # Dentro del contenedor no hay ~/.aws/config: la región se pasa explícita (como al predictor)
        self.region = region or os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "us-east-1"
        self.dims = [{"Name": k, "Value": v} for k, v in (dimensiones or {"Servicio": "api"}).items()]
        self.intervalo = intervalo_s
        self._lock = threading.Lock()
        self._lat: list[float] = []
        self._estados: Counter = Counter()
        self._parar = threading.Event()
        self._hilo: threading.Thread | None = None

    @property
    def cliente(self):
        if self._cliente is None:
            import boto3

            self._cliente = boto3.client("cloudwatch", region_name=self.region)
        return self._cliente

    def registrar(self, estado_http: int, ms: float):
        with self._lock:
            self._lat.append(ms)
            self._estados[estado_http // 100] += 1

    def construir_datos(self) -> list[dict]:
        """Vacía el acumulador y devuelve la lista MetricData (también se usa en las pruebas)."""
        with self._lock:
            lat, est = self._lat, self._estados
            self._lat, self._estados = [], Counter()
        d = self.dims
        datos = [
            {"MetricName": "Heartbeat", "Dimensions": d, "Value": 1.0, "Unit": "Count"},
            {"MetricName": "Solicitudes", "Dimensions": d, "Value": float(len(lat)), "Unit": "Count"},
            {"MetricName": "Errores5xx", "Dimensions": d, "Value": float(est[5]), "Unit": "Count"},
            {"MetricName": "Errores4xx", "Dimensions": d, "Value": float(est[4]), "Unit": "Count"},
        ]
        if lat:
            valores, cuentas = _agrupar(lat)
            for i in range(0, len(valores), MAX_VALORES):
                datos.append({"MetricName": "Latencia", "Dimensions": d, "Unit": "Milliseconds",
                              "Values": valores[i:i + MAX_VALORES], "Counts": cuentas[i:i + MAX_VALORES]})
        return datos

    def publicar(self):
        datos = self.construir_datos()
        try:
            for i in range(0, len(datos), 20):  # PutMetricData acepta hasta 1000; se envía en lotes pequeños
                self.cliente.put_metric_data(Namespace=NAMESPACE, MetricData=datos[i:i + 20])
        except Exception as e:  # noqa: BLE001 - la observabilidad nunca debe tumbar la API
            log.warning(f"No se pudieron publicar métricas en CloudWatch: {e}")

    def _bucle(self):
        while not self._parar.wait(self.intervalo):
            self.publicar()

    def iniciar(self):
        if self._hilo is None:
            self._hilo = threading.Thread(target=self._bucle, name="cloudwatch-metrics", daemon=True)
            self._hilo.start()
            log.info(f"Métricas CloudWatch activas ({NAMESPACE}, cada {self.intervalo} s)")

    def detener(self):
        self._parar.set()

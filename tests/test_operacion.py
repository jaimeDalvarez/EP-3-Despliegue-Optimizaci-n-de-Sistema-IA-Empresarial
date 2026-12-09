"""Pruebas de la capa de operación (EFT): métricas en CloudWatch, puerta de calidad, CD y alarmas."""
import copy
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "infra"))
sys.path.insert(0, str(REPO / "sagemaker"))

from shopfast.observabilidad import MetricasCloudWatch  # noqa: E402


class FakeCloudWatch:
    def __init__(self, falla=False):
        self.llamadas, self.falla = [], falla

    def put_metric_data(self, Namespace, MetricData):  # noqa: N803 - firma de boto3
        if self.falla:
            raise RuntimeError("sin red")
        self.llamadas.append((Namespace, MetricData))


def _por_nombre(datos):
    out = {}
    for d in datos:
        out.setdefault(d["MetricName"], []).append(d)
    return out


def test_cp28_metricas_cloudwatch_agrega_y_reinicia():
    m = MetricasCloudWatch(cliente=FakeCloudWatch())
    for estado, ms in [(200, 40.2), (200, 39.8), (200, 120), (429, 5), (503, 900)]:
        m.registrar(estado, ms)
    d = _por_nombre(m.construir_datos())
    assert d["Heartbeat"][0]["Value"] == 1
    assert d["Solicitudes"][0]["Value"] == 5
    assert d["Errores5xx"][0]["Value"] == 1 and d["Errores4xx"][0]["Value"] == 1
    lat = d["Latencia"][0]
    assert sum(lat["Counts"]) == 5 and lat["Values"] == sorted(lat["Values"])
    assert 40.0 in lat["Values"] and lat["Counts"][lat["Values"].index(40.0)] == 2   # 40,2 y 39,8 → 40 ms ×2
    vacio = _por_nombre(m.construir_datos())  # el acumulador se vació: solo latido y ceros
    assert vacio["Solicitudes"][0]["Value"] == 0 and "Latencia" not in vacio


def test_cp35_cliente_cloudwatch_con_region_explicita(monkeypatch):
    """Defecto encontrado en AWS: dentro del contenedor boto3 no tenía región y el heartbeat nunca llegaba."""
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    m = MetricasCloudWatch()
    assert m.cliente.meta.region_name == "us-east-1"
    assert MetricasCloudWatch(region="sa-east-1").cliente.meta.region_name == "sa-east-1"


def test_cp29_cloudwatch_caido_no_afecta_la_api():
    m = MetricasCloudWatch(cliente=FakeCloudWatch(falla=True))
    m.registrar(200, 10)
    m.publicar()  # no lanza excepción


def test_cp30_middleware_alimenta_cloudwatch_sin_contar_health(client):
    import api.main as main
    from conftest import API_KEY

    fake = FakeCloudWatch()
    main.estado.cloudwatch = MetricasCloudWatch(cliente=fake)
    try:
        client.get("/health")
        client.get("/v1/recomendaciones/USR_04235?top_n=3", headers={"X-API-Key": API_KEY})
        client.get("/v1/recomendaciones/USR_04235")  # sin clave → 401
        main.estado.cloudwatch.publicar()
    finally:
        main.estado.cloudwatch = None
    d = _por_nombre(fake.llamadas[0][1] + sum((x[1] for x in fake.llamadas[1:]), []))
    assert fake.llamadas[0][0] == "ShopFast/API"
    assert d["Solicitudes"][0]["Value"] == 2 and d["Errores4xx"][0]["Value"] == 1


def test_cp31_puerta_de_calidad_rechaza_modelo_degradado():
    from validar_modelo import evaluar

    metricas = json.loads((REPO / "artifacts/serving/metrics.json").read_text(encoding="utf-8"))
    assert evaluar(metricas) == []                      # el modelo actual aprueba
    peor = copy.deepcopy(metricas)
    for fila in peor["metricas_test"]:
        if fila["etiqueta"] == "is_conversion":
            fila["recall"] = 0.0                         # el error de EP2: recall de compra 0 %
    assert any("is_conversion.recall" in f for f in evaluar(peor))


def test_cp32_despliegue_verifica_version_y_salud():
    from actualizar_app import comandos_despliegue

    cmds = "\n".join(comandos_despliegue("bucket-x", "us-east-1", "abc1234", "api"))
    assert "releases/abc1234.zip" in cmds
    assert "APP_VERSION=abc1234" in cmds
    assert "docker compose up -d --build --remove-orphans api" in cmds
    assert cmds.count('"version":"abc1234"') >= 2       # espera activa + verificación final
    assert cmds.splitlines()[0] == "set -e"             # cualquier paso fallido aborta y gatilla el rollback


@pytest.mark.parametrize("nombre,umbral", [
    ("shopfast-api-latencia-p95-advertencia", 500),      # requisito de negocio
    ("shopfast-api-latencia-p95-critica", 1500),         # alerta crítica del caso
    ("shopfast-api-tasa-error-critica", 5),              # error > 5 %
])
def test_cp33_alarmas_alineadas_con_el_caso(nombre, umbral):
    from monitoreo import alarmas

    a = {x["AlarmName"]: x for x in alarmas("shopfast-endpoint", "i-123")}
    assert a[nombre]["Threshold"] == umbral
    assert a["shopfast-api-sin-heartbeat"]["TreatMissingData"] == "breaching"


def test_cp34_alarmas_de_rollback_existen():
    from deploy import ALARMAS_ROLLBACK
    from monitoreo import alarmas

    nombres = {x["AlarmName"] for x in alarmas("shopfast-endpoint", None)}
    assert set(ALARMAS_ROLLBACK) <= nombres

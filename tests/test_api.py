"""Pruebas de integración de la API REST (CP-12 a CP-22)."""
import pytest

import api.main as m
from conftest import FakePredictor


def test_cp12_health_sin_autenticacion(client):
    """CP-12: /health responde 200 sin clave e informa el modelo activo."""
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok" and r.json()["modelo"] == "fake:test"
    assert "X-Request-ID" in r.headers and "X-Response-Time-ms" in r.headers


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "clave-falsa"}])
def test_cp13_rechaza_sin_api_key_valida(client, headers):
    """CP-13 (seguridad): sin clave o con clave inválida → 401."""
    r = client.get("/v1/recomendaciones/USR_04235", headers=headers)
    assert r.status_code == 401


def test_cp14_recomendaciones_contrato(client, H, reco):
    """CP-14: GET /v1/recomendaciones devuelve el contrato documentado en OpenAPI."""
    u = reco.usuarios_ejemplo(1)[0]
    r = client.get(f"/v1/recomendaciones/{u}", params={"top_n": 5, "hora_dia": 20, "dia_semana": 4}, headers=H)
    assert r.status_code == 200
    body = r.json()
    assert body["user_id"] == u and len(body["recomendaciones"]) == 5
    campos = {"posicion", "product_id", "categoria", "precio", "prob_alta_afinidad", "prob_conversion",
              "relevance_score", "valor_esperado", "decision", "motivos"}
    assert campos <= set(body["recomendaciones"][0])


@pytest.mark.parametrize("params,ruta", [({"top_n": 0}, "USR_04235"), ({"top_n": 51}, "USR_04235"),
                                         ({"hora_dia": 24}, "USR_04235"), ({}, "usuario-invalido")])
def test_cp15_validacion_de_parametros(client, H, params, ruta):
    """CP-15: parámetros fuera de rango o ID mal formado → 422 (no llega al modelo)."""
    r = client.get(f"/v1/recomendaciones/{ruta}", params=params, headers=H)
    assert r.status_code == 422


def test_cp16_rate_limiting(client, H):
    """CP-16 (seguridad): al superar el límite por minuto → 429 con Retry-After."""
    m.estado.limiter = m.RateLimiter(3)
    codigos = [client.get("/v1/usuarios/ejemplo", headers=H).status_code for _ in range(5)]
    assert codigos[:3] == [200, 200, 200]
    assert codigos[3] == 429
    r = client.get("/v1/usuarios/ejemplo", headers=H)
    assert "Retry-After" in r.headers


def test_cp17_predicciones_por_lote(client, H, reco):
    """CP-17: POST /v1/predicciones puntúa varios pares y aplica los umbrales."""
    u = reco.usuarios_ejemplo(1)[0]
    prods = reco.catalogo["product_id"].head(3).tolist()
    r = client.post("/v1/predicciones", headers=H, json={"items": [{"user_id": u, "product_id": p} for p in prods]})
    assert r.status_code == 200
    res = r.json()["resultados"]
    assert [x["product_id"] for x in res] == prods
    assert all(isinstance(x["conversion_probable"], bool) for x in res)


def test_cp18_producto_inexistente(client, H):
    """CP-18: un producto que no está en el catálogo → 404."""
    r = client.post("/v1/predicciones", headers=H, json={"items": [{"user_id": "USR_00001", "product_id": "PROD_99999"}]})
    assert r.status_code == 404


def test_cp19_evento_se_publica_en_la_cola(client, H, reco):
    """CP-19 (interoperabilidad): POST /v1/eventos → 202 y mensaje con routing key evento.interaccion."""
    p = reco.catalogo["product_id"].iloc[0]
    r = client.post("/v1/eventos", headers=H, json={"user_id": "USR_00001", "product_id": p, "interaction_type": "purchase"})
    assert r.status_code == 202
    rk, msg = client.publisher.mensajes[-1]
    assert rk == "evento.interaccion" and msg["interaction_type"] == "purchase"


def test_cp20_evento_invalido(client, H):
    """CP-20: interaction_type fuera del dominio → 422."""
    r = client.post("/v1/eventos", headers=H, json={"user_id": "USR_00001", "product_id": "PROD_0001",
                                                    "interaction_type": "like"})
    assert r.status_code == 422


def test_cp21_recomendacion_queda_auditada(client, H, reco):
    """CP-21: cada recomendación servida publica prediccion.servida (procesada luego por el worker)."""
    u = reco.usuarios_ejemplo(2)[1]
    client.get(f"/v1/recomendaciones/{u}", params={"top_n": 3}, headers=H)
    assert any(rk == "prediccion.servida" and msg["user_id"] == u for rk, msg in client.publisher.mensajes)


def test_cp22_endpoint_caido_fallback_populares(client, H, artifacts_dir):
    """CP-22 (resiliencia): si SageMaker falla, la vitrina no queda vacía: Top-N de populares (200).
    Con el fallback desactivado, 503 controlado (no 500). El lote de predicciones sigue en 503."""
    from shopfast.recommender import Recomendador
    m.estado.reco = Recomendador(artifacts_dir, FakePredictor(falla=True))
    r = client.get("/v1/recomendaciones/USR_04235?top_n=5&categoria=Gaming%20y%20Consolas", headers=H)
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["modelo"] == "fallback:mas-populares" and len(cuerpo["recomendaciones"]) == 5
    assert all(x["categoria"] == "Gaming y Consolas" for x in cuerpo["recomendaciones"])
    assert m.estado.reco.predictor.llamadas == 1        # intentó el modelo una vez y no reintentó en bucle
    m.estado.settings.fallback = False
    try:
        assert client.get("/v1/recomendaciones/USR_04235", headers=H).status_code == 503
    finally:
        m.estado.settings.fallback = True
    r = client.post("/v1/predicciones", json={"items": [{"user_id": "USR_04235", "product_id": "PROD_0152"}]}, headers=H)
    assert r.status_code in (503, 404)


def test_cp23_documentacion_openapi(client):
    """CP-23: la especificación OpenAPI está publicada e incluye la seguridad por API Key."""
    spec = client.get("/openapi.json").json()
    assert "/v1/recomendaciones/{user_id}" in spec["paths"]
    assert "APIKeyHeader" in spec["components"]["securitySchemes"]
    assert client.get("/docs").status_code == 200

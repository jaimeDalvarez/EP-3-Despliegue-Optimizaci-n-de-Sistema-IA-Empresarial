"""Pruebas unitarias del motor de recomendación (CP-07 a CP-11)."""
from conftest import FakePredictor


def test_cp07_top_n_ordenado_por_relevancia(reco):
    """CP-07: devuelve exactamente N productos ordenados de mayor a menor relevancia."""
    u = reco.usuarios_ejemplo(1)[0]
    res = reco.recomendar(u, top_n=10)
    scores = [r["relevance_score"] for r in res["recomendaciones"]]
    assert len(scores) == 10
    assert scores == sorted(scores, reverse=True)
    assert [r["posicion"] for r in res["recomendaciones"]] == list(range(1, 11))


def test_cp08_filtros_de_negocio(reco):
    """CP-08: filtros de categoría, precio máximo y diversificación se respetan."""
    u = reco.usuarios_ejemplo(1)[0]
    res = reco.recomendar(u, top_n=10, categoria="Gaming y Consolas", precio_max=300)
    assert all(r["categoria"] == "Gaming y Consolas" and r["precio"] <= 300 for r in res["recomendaciones"])
    div = reco.recomendar(u, top_n=12, max_por_categoria=2)
    cats = [r["categoria"] for r in div["recomendaciones"]]
    assert max(cats.count(c) for c in set(cats)) <= 2


def test_cp09_cada_recomendacion_tiene_explicacion(reco):
    """CP-09 (interpretabilidad): toda recomendación trae probabilidades, decisión y al menos un motivo."""
    u = reco.usuarios_ejemplo(1)[0]
    for r in reco.recomendar(u, top_n=5)["recomendaciones"]:
        assert 0 <= r["prob_alta_afinidad"] <= 1 and 0 <= r["prob_conversion"] <= 1
        assert r["decision"] in {"Priorizar en portada", "Mostrar con incentivo de compra",
                                 "Mostrar como sugerencia", "Baja prioridad"}
        assert len(r["motivos"]) >= 1


def test_cp10_cache_evita_reinvocar_el_modelo(artifacts_dir):
    """CP-10 (optimización): la segunda solicitud idéntica sale de caché sin llamar al endpoint."""
    from shopfast.recommender import Recomendador
    pred = FakePredictor()
    r = Recomendador(artifacts_dir, pred)
    u = r.usuarios_ejemplo(1)[0]
    a = r.recomendar(u, top_n=5)
    b = r.recomendar(u, top_n=5)
    assert pred.llamadas == 1
    assert a["cache"] is False and b["cache"] is True
    assert a["recomendaciones"] == b["recomendaciones"]


def test_cp11_cliente_nuevo_recibe_recomendaciones(reco):
    """CP-11 (cold start): un cliente sin historial igual recibe un Top-N."""
    res = reco.recomendar("USR_999999", top_n=5)
    assert res["usuario_conocido"] is False
    assert len(res["recomendaciones"]) == 5

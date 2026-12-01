"""Fixtures: artefactos pequeños construidos desde el dataset real y un predictor falso."""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from shopfast.features import (Preprocesador, TARGETS, agregar_temporales, aplicar_perfiles,  # noqa: E402
                               construir_perfiles, crear_etiquetas, guardar_artefactos_serving)

API_KEY = "clave-de-prueba"


class FakePredictor:
    """Determinista: la probabilidad crece con la afinidad por categoría y la tasa del producto."""

    nombre = "fake:test"

    def __init__(self, falla: bool = False):
        self.falla = falla
        self.llamadas = 0

    def predict(self, X):
        self.llamadas += 1
        if self.falla:
            raise RuntimeError("endpoint caído")
        z1 = X[:, 8] + X[:, 10]    # u_afinidad_categoria + p_tasa_high (escaladas)
        z2 = X[:, 8] + X[:, 11]    # u_afinidad_categoria + p_tasa_conv
        return np.column_stack([1 / (1 + np.exp(-z1)), 1 / (1 + np.exp(-z2))])


@pytest.fixture(scope="session")
def muestra():
    df = pd.read_csv(REPO / "data" / "shopfast_dataset_150000-v2.csv", nrows=6000)
    return agregar_temporales(crear_etiquetas(df))


@pytest.fixture(scope="session")
def artifacts_dir(tmp_path_factory, muestra):
    d = tmp_path_factory.mktemp("serving")
    X, y = muestra.drop(columns=TARGETS), muestra[TARGETS]
    perf = construir_perfiles(X, y)
    prep = Preprocesador().fit(aplicar_perfiles(X, perf))
    cat = muestra[["product_id", "categoria", "precio"]].drop_duplicates("product_id")
    guardar_artefactos_serving(d, perf, prep, cat,
                               {"umbrales": {"is_high_rating": 0.5, "is_conversion": 0.5},
                                "feature_names": prep.feature_names})
    (d / "metrics.json").write_text(json.dumps({"metricas_test": []}))
    return str(d)


@pytest.fixture
def reco(artifacts_dir):
    from shopfast.recommender import Recomendador
    return Recomendador(artifacts_dir, FakePredictor())


@pytest.fixture
def client(artifacts_dir, reco):
    from fastapi.testclient import TestClient
    import api.main as m
    from shopfast.messaging import NullPublisher

    s = m.Settings()
    s.api_keys = {API_KEY}
    s.rate_limit = 1000
    s.artifacts_dir = artifacts_dir
    s.events_db = "/nonexistent/db.sqlite"
    pub = NullPublisher()
    m.inicializar(settings=s, reco=reco, publisher=pub)
    with TestClient(m.app) as c:
        c.publisher = pub
        yield c


@pytest.fixture
def H():
    return {"X-API-Key": API_KEY}

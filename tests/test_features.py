"""Pruebas unitarias de la ingeniería de características (CP-01 a CP-06)."""
import numpy as np
import pandas as pd

from shopfast.features import (NUM_COLS, Preprocesador, TARGET_ENCODED, aplicar_perfiles, construir_perfiles,
                               crear_etiquetas, agregar_temporales, features_train_oof)


def test_cp01_etiquetas_de_negocio():
    """CP-01: rating >= 4 → is_high_rating; add_to_cart/purchase → is_conversion."""
    df = pd.DataFrame({"rating": [3.9, 4.0, 5.0, 2.0],
                       "interaction_type": ["view", "click", "purchase", "add_to_cart"]})
    out = crear_etiquetas(df)
    assert out["is_high_rating"].tolist() == [0, 1, 1, 0]
    assert out["is_conversion"].tolist() == [0, 0, 1, 1]


def test_cp02_variables_temporales():
    """CP-02: hora, día de la semana y fin de semana se extraen del timestamp."""
    df = pd.DataFrame({"timestamp": ["2026-11-28 21:15:00", "2026-11-30 08:00:00"]})  # sábado, lunes
    out = agregar_temporales(df)
    assert out["hora_dia"].tolist() == [21, 8]
    assert out["dia_semana"].tolist() == [5, 0]
    assert out["es_fin_semana"].tolist() == [1, 0]


def test_cp03_oof_evita_fuga_de_datos(muestra):
    """CP-03: con OOF la tasa del usuario de una fila no depende de su propia etiqueta."""
    X = muestra[["user_id", "product_id", "categoria", "precio"]].reset_index(drop=True)
    y = muestra[["is_high_rating", "is_conversion"]].reset_index(drop=True)
    y_inv = y.copy()
    y_inv.loc[0, "is_high_rating"] = 1 - y_inv.loc[0, "is_high_rating"]   # cambiar SOLO la etiqueta de la fila 0
    a = features_train_oof(X, y, seed=1)
    b = features_train_oof(X, y_inv, seed=1)
    assert a.loc[0, "u_tasa_high"] == b.loc[0, "u_tasa_high"]             # su feature no cambia
    con_fuga_a = aplicar_perfiles(X, construir_perfiles(X, y))
    con_fuga_b = aplicar_perfiles(X, construir_perfiles(X, y_inv))
    assert con_fuga_a.loc[0, "u_tasa_high"] != con_fuga_b.loc[0, "u_tasa_high"]  # la versión con fuga sí cambia
    assert set(TARGET_ENCODED) <= set(a.columns)


def test_cp04_usuario_y_producto_nuevos_reciben_valores_por_defecto(muestra):
    """CP-04 (cold start): IDs desconocidos usan los promedios globales, sin nulos."""
    X, y = muestra, muestra[["is_high_rating", "is_conversion"]]
    perf = construir_perfiles(X, y)
    nuevo = pd.DataFrame([{"user_id": "USR_999999", "product_id": "PROD_99999", "categoria": "Gaming y Consolas",
                           "precio": 100.0, "hora_dia": 10, "dia_semana": 1, "es_fin_semana": 0}])
    f = aplicar_perfiles(nuevo, perf)
    assert not f[NUM_COLS].isna().any().any()
    assert f.loc[0, "u_interacciones"] == 0
    assert f.loc[0, "p_tasa_conv"] == perf["defaults"]["p_tasa_conv"]


def test_cp05_preprocesador_serializable_da_mismo_resultado(muestra):
    """CP-05: el preprocesador exportado a JSON transforma igual que el original (sin training/serving skew)."""
    X, y = muestra, muestra[["is_high_rating", "is_conversion"]]
    f = aplicar_perfiles(X, construir_perfiles(X, y))
    p1 = Preprocesador().fit(f)
    p2 = Preprocesador.from_dict(p1.to_dict())
    np.testing.assert_allclose(p1.transform(f), p2.transform(f))
    assert p1.transform(f).shape[1] == len(p1.feature_names)


def test_cp06_categoria_desconocida_no_rompe(muestra):
    """CP-06: una categoría no vista produce one-hot en cero y recorta outliers por IQR."""
    X, y = muestra, muestra[["is_high_rating", "is_conversion"]]
    f = aplicar_perfiles(X, construir_perfiles(X, y))
    prep = Preprocesador().fit(f)
    raro = f.head(1).copy()
    raro["categoria"] = "Categoría inexistente"
    raro["precio"] = 1e9
    fila = prep.transform(raro)[0]
    assert fila[len(prep.num_cols):].sum() == 0
    lim = prep.limites_iqr["precio"][1]
    assert fila[0] == (lim - prep.centro["precio"]) / prep.escala["precio"]

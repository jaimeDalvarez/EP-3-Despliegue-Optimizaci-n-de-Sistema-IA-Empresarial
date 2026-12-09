"""
Motor de recomendación Top-N de ShopFast.

Separa dos responsabilidades:
  * Predictor: quién ejecuta la red neuronal (endpoint de SageMaker en
    producción, modelo local en desarrollo, uno falso en los tests).
  * Recomendador: arma las features de los candidatos, llama al predictor,
    ordena, filtra y explica cada recomendación en lenguaje de negocio.
"""
from __future__ import annotations

import json
import time
from collections import OrderedDict
from typing import Protocol

import numpy as np
import pandas as pd

from .features import aplicar_perfiles, cargar_artefactos_serving


# --------------------------------------------------------------------------- #
# Predictores
# --------------------------------------------------------------------------- #
class Predictor(Protocol):
    nombre: str

    def predict(self, X: np.ndarray) -> np.ndarray:
        """Recibe la matriz preprocesada (n, 21) y devuelve probabilidades (n, 2)."""


class SageMakerPredictor:
    """Invoca el endpoint de TensorFlow Serving en SageMaker."""

    def __init__(self, endpoint_name: str, region: str = "us-east-1", batch_size: int = 1000):
        import boto3
        from botocore.config import Config

        self.nombre = f"sagemaker:{endpoint_name}"
        self.endpoint_name = endpoint_name
        self.batch_size = batch_size
        self.client = boto3.client(
            "sagemaker-runtime",
            region_name=region,
            config=Config(retries={"max_attempts": 3, "mode": "standard"}, read_timeout=10, connect_timeout=3),
        )

    def predict(self, X: np.ndarray) -> np.ndarray:
        salidas = []
        for i in range(0, len(X), self.batch_size):
            lote = np.round(X[i : i + self.batch_size], 5).tolist()
            resp = self.client.invoke_endpoint(
                EndpointName=self.endpoint_name,
                ContentType="application/json",
                Accept="application/json",
                Body=json.dumps({"instances": lote}),
            )
            salidas.append(np.asarray(json.loads(resp["Body"].read())["predictions"], dtype=float))
        return np.vstack(salidas)


class TFServingPredictor:
    """
    Llama a un contenedor tensorflow/serving por HTTP. Es el mismo servidor que
    corre dentro del endpoint de SageMaker, así que sirve para desarrollo local
    y como plan B de la demo si AWS no está disponible.
    """

    def __init__(self, url: str = "http://localhost:8501/v1/models/model:predict", batch_size: int = 1000):
        import requests

        self.nombre = f"tfserving:{url}"
        self.url, self.batch_size = url, batch_size
        self._s = requests.Session()

    def predict(self, X: np.ndarray) -> np.ndarray:
        salidas = []
        for i in range(0, len(X), self.batch_size):
            r = self._s.post(self.url, json={"instances": np.round(X[i : i + self.batch_size], 5).tolist()}, timeout=10)
            r.raise_for_status()
            salidas.append(np.asarray(r.json()["predictions"], dtype=float))
        return np.vstack(salidas)


class LocalPredictor:
    """Carga el SavedModel exportado (útil para desarrollo sin AWS)."""

    def __init__(self, saved_model_dir: str):
        import tensorflow as tf

        self.nombre = f"local:{saved_model_dir}"
        self._fn = tf.saved_model.load(saved_model_dir).signatures["serving_default"]

    def predict(self, X: np.ndarray) -> np.ndarray:
        import tensorflow as tf

        out = self._fn(tf.constant(X, dtype=tf.float32))
        return np.asarray(list(out.values())[0])


# --------------------------------------------------------------------------- #
# Caché pequeña con expiración (optimización de latencia y costo)
# --------------------------------------------------------------------------- #
class TTLCache:
    def __init__(self, maxsize: int = 2048, ttl_s: float = 300):
        self.maxsize, self.ttl = maxsize, ttl_s
        self._d: OrderedDict = OrderedDict()
        self.hits = self.misses = 0

    def get(self, key):
        item = self._d.get(key)
        if item and time.monotonic() - item[0] < self.ttl:
            self._d.move_to_end(key)
            self.hits += 1
            return item[1]
        self.misses += 1
        return None

    def set(self, key, value):
        self._d[key] = (time.monotonic(), value)
        self._d.move_to_end(key)
        while len(self._d) > self.maxsize:
            self._d.popitem(last=False)


# --------------------------------------------------------------------------- #
# Recomendador
# --------------------------------------------------------------------------- #
class Recomendador:
    PESO_AFINIDAD = 0.6
    PESO_CONVERSION = 0.4

    def __init__(self, artifacts_dir: str, predictor: Predictor, cache_ttl_s: float = 300):
        self.perfiles, self.prep, self.catalogo, self.meta = cargar_artefactos_serving(artifacts_dir)
        self.predictor = predictor
        self.umbrales = self.meta.get("umbrales", {"is_high_rating": 0.5, "is_conversion": 0.5})
        self.cache = TTLCache(ttl_s=cache_ttl_s)
        d = self.perfiles["defaults"]
        self._g_conv, self._g_high = d["p_tasa_conv"], d["p_tasa_high"]
        self._usuarios = set(self.perfiles["user_stats"]["user_id"])
        self._productos = self.catalogo.set_index("product_id")
        self._pop_p80 = float(self.perfiles["prod_stats"]["p_popularidad"].quantile(0.8))

    # ---- utilidades ---------------------------------------------------------
    def usuario_conocido(self, user_id: str) -> bool:
        return user_id in self._usuarios

    def producto_existe(self, product_id: str) -> bool:
        return product_id in self._productos.index

    def usuarios_ejemplo(self, n: int = 20) -> list[str]:
        us = self.perfiles["user_stats"].sort_values("u_interacciones", ascending=False)
        return us["user_id"].head(n).tolist()

    def _features(self, pares: pd.DataFrame) -> pd.DataFrame:
        """pares: user_id, product_id, categoria, precio, hora_dia, dia_semana."""
        df = pares.copy()
        df["es_fin_semana"] = (df["dia_semana"] >= 5).astype(int)
        return aplicar_perfiles(df, self.perfiles)

    def _explicar(self, f: pd.Series, categoria: str) -> list[str]:
        """Motivos en lenguaje de negocio, a partir de las variables del modelo."""
        motivos = []
        afin_base = self.perfiles["defaults"]["u_afinidad_categoria"]
        if f["u_afinidad_categoria"] >= 1.5 * afin_base:
            motivos.append(f"El cliente concentra {f['u_afinidad_categoria']:.0%} de su actividad en {categoria}")
        if f["p_tasa_conv"] >= 1.1 * self._g_conv:
            motivos.append(f"Producto que convierte sobre el promedio ({f['p_tasa_conv']:.0%} vs {self._g_conv:.0%})")
        if f["p_tasa_high"] >= 1.15 * self._g_high:
            motivos.append(f"Producto bien valorado ({f['p_tasa_high']:.0%} de valoraciones ≥ 4)")
        if 0.6 <= f["ratio_precio_usuario"] <= 1.5:
            motivos.append("Precio dentro del rango que el cliente suele mirar")
        if f["p_popularidad"] >= self._pop_p80:
            motivos.append("Producto popular (20 % con más interacciones)")
        if f["u_interacciones"] == 0:
            motivos.append("Cliente nuevo: recomendación basada en popularidad y calidad del producto")
        return motivos or ["Puntaje alto del modelo combinando afinidad y probabilidad de compra"]

    def _decision(self, p_high: float, p_conv: float) -> str:
        alta = p_high >= self.umbrales["is_high_rating"]
        compra = p_conv >= self.umbrales["is_conversion"]
        if alta and compra:
            return "Priorizar en portada"
        if compra:
            return "Mostrar con incentivo de compra"
        if alta:
            return "Mostrar como sugerencia"
        return "Baja prioridad"

    # ---- casos de uso -------------------------------------------------------
    def populares(self, top_n: int = 10, categoria: str | None = None, precio_max: float | None = None) -> list[dict]:
        """Fallback sin modelo: productos con más interacciones y mejor tasa histórica de compra.

        Se usa cuando el endpoint no responde. No invoca a SageMaker y responde en milisegundos,
        así la vitrina nunca queda vacía (requisito de confiabilidad del caso)."""
        ps = self.perfiles["prod_stats"].merge(self.catalogo, on="product_id")
        if categoria:
            ps = ps[ps["categoria"] == categoria]
        if precio_max is not None:
            ps = ps[ps["precio"] <= precio_max]
        ps = ps.assign(score=ps["p_popularidad"].rank(pct=True) * 0.5 + ps["p_tasa_conv"].rank(pct=True) * 0.5)
        recs = []
        for pos, (_, r) in enumerate(ps.nlargest(top_n, "score").iterrows(), start=1):
            ph, pc = float(r["p_tasa_high"]), float(r["p_tasa_conv"])
            recs.append({
                "posicion": pos, "product_id": r["product_id"], "categoria": r["categoria"],
                "precio": round(float(r["precio"]), 2),
                "prob_alta_afinidad": round(ph, 4), "prob_conversion": round(pc, 4),
                "relevance_score": round(self.PESO_AFINIDAD * ph + self.PESO_CONVERSION * pc, 4),
                "valor_esperado": round(pc * float(r["precio"]), 2),
                "decision": "Fallback: más populares",
                "motivos": ["Modelo no disponible: se muestran los productos más populares que más convierten "
                            "(tasas históricas, no personalizadas)"],
            })
        return recs

    def puntuar_pares(self, items: list[dict], hora_dia: int, dia_semana: int) -> list[dict]:
        """Probabilidad de alta afinidad y de conversión para pares usuario-producto."""
        filas = []
        for it in items:
            prod = self._productos.loc[it["product_id"]]
            filas.append({
                "user_id": it["user_id"],
                "product_id": it["product_id"],
                "categoria": prod["categoria"],
                "precio": float(prod["precio"]),
                "hora_dia": it.get("hora_dia", hora_dia),
                "dia_semana": it.get("dia_semana", dia_semana),
            })
        pares = pd.DataFrame(filas)
        feats = self._features(pares)
        probs = self.predictor.predict(self.prep.transform(feats))
        out = []
        for i, fila in enumerate(filas):
            ph, pc = float(probs[i, 0]), float(probs[i, 1])
            out.append({
                **{k: fila[k] for k in ("user_id", "product_id", "categoria", "precio")},
                "prob_alta_afinidad": round(ph, 4),
                "prob_conversion": round(pc, 4),
                "alta_afinidad": ph >= self.umbrales["is_high_rating"],
                "conversion_probable": pc >= self.umbrales["is_conversion"],
                "decision": self._decision(ph, pc),
                "motivos": self._explicar(feats.iloc[i], fila["categoria"]),
            })
        return out

    def recomendar(
        self,
        user_id: str,
        top_n: int = 10,
        hora_dia: int = 18,
        dia_semana: int = 2,
        categoria: str | None = None,
        precio_max: float | None = None,
        orden: str = "relevancia",
        max_por_categoria: int | None = None,
    ) -> dict:
        key = (user_id, top_n, hora_dia, dia_semana, categoria, precio_max, orden, max_por_categoria)
        cached = self.cache.get(key)
        if cached is not None:
            return {**cached, "cache": True}

        cand = self.catalogo.copy()
        if categoria:
            cand = cand[cand["categoria"] == categoria]
        if precio_max is not None:
            cand = cand[cand["precio"] <= precio_max]
        if cand.empty:
            res = {"user_id": user_id, "usuario_conocido": self.usuario_conocido(user_id), "recomendaciones": []}
            self.cache.set(key, res)
            return {**res, "cache": False}

        cand = cand.reset_index(drop=True)
        cand["user_id"] = user_id
        cand["hora_dia"] = hora_dia
        cand["dia_semana"] = dia_semana
        feats = self._features(cand)
        probs = self.predictor.predict(self.prep.transform(feats))

        cand["prob_alta_afinidad"] = probs[:, 0]
        cand["prob_conversion"] = probs[:, 1]
        cand["relevance_score"] = self.PESO_AFINIDAD * probs[:, 0] + self.PESO_CONVERSION * probs[:, 1]
        cand["valor_esperado"] = cand["prob_conversion"] * cand["precio"]
        col_orden = "valor_esperado" if orden == "valor_esperado" else "relevance_score"
        ordenados = cand.sort_values(col_orden, ascending=False)
        if max_por_categoria:
            # Regla de negocio: diversificar la vitrina (no más de N por categoría)
            ordenados = ordenados[ordenados.groupby("categoria").cumcount() < max_por_categoria]
        top = ordenados.head(top_n)

        recs = []
        for pos, (idx, r) in enumerate(top.iterrows(), start=1):
            recs.append({
                "posicion": pos,
                "product_id": r["product_id"],
                "categoria": r["categoria"],
                "precio": round(float(r["precio"]), 2),
                "prob_alta_afinidad": round(float(r["prob_alta_afinidad"]), 4),
                "prob_conversion": round(float(r["prob_conversion"]), 4),
                "relevance_score": round(float(r["relevance_score"]), 4),
                "valor_esperado": round(float(r["valor_esperado"]), 2),
                "decision": self._decision(r["prob_alta_afinidad"], r["prob_conversion"]),
                "motivos": self._explicar(feats.loc[idx], r["categoria"]),
            })
        res = {
            "user_id": user_id,
            "usuario_conocido": self.usuario_conocido(user_id),
            "candidatos_evaluados": int(len(cand)),
            "orden": col_orden,
            "recomendaciones": recs,
        }
        self.cache.set(key, res)
        return {**res, "cache": False}

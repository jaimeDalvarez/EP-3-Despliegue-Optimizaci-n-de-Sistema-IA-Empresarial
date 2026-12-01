"""
Ingeniería de características de ShopFast, compartida por el entrenamiento
(notebook) y por la API de inferencia.

Tener una sola implementación evita el "training/serving skew": la API
transforma los datos exactamente igual que el notebook al entrenar.

Solo depende de numpy y pandas, para que la imagen de la API sea liviana y
no dependa de la versión de scikit-learn con que se entrenó.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

TARGETS = ["is_high_rating", "is_conversion"]
CAT_COLS = ["categoria"]
NUM_COLS = [
    "precio",
    "hora_dia",
    "dia_semana",
    "es_fin_semana",
    "u_interacciones",
    "u_tasa_high",
    "u_tasa_conv",
    "u_precio_promedio",
    "u_afinidad_categoria",
    "p_popularidad",
    "p_tasa_high",
    "p_tasa_conv",
    "ratio_precio_usuario",
]
# Columnas que se calculan a partir de la etiqueta: deben ir fuera de pliegue (OOF)
TARGET_ENCODED = ["u_tasa_high", "u_tasa_conv", "p_tasa_high", "p_tasa_conv"]

M_USER = 5.0   # suavizado bayesiano (m-estimate) por usuario
M_PROD = 10.0  # suavizado bayesiano por producto


# --------------------------------------------------------------------------- #
# Etiquetas y variables temporales
# --------------------------------------------------------------------------- #
def crear_etiquetas(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["is_high_rating"] = (out["rating"] >= 4.0).astype(int)
    out["is_conversion"] = out["interaction_type"].isin(["add_to_cart", "purchase"]).astype(int)
    return out


def agregar_temporales(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    ts = pd.to_datetime(out["timestamp"])
    out["hora_dia"] = ts.dt.hour
    out["dia_semana"] = ts.dt.dayofweek
    out["es_fin_semana"] = (ts.dt.dayofweek >= 5).astype(int)
    return out


# --------------------------------------------------------------------------- #
# Perfiles de comportamiento (usuario / producto)
# --------------------------------------------------------------------------- #
def construir_perfiles(X_tr: pd.DataFrame, y_tr: pd.DataFrame) -> dict:
    """Calcula los perfiles de usuario y producto SOLO con datos de entrenamiento."""
    t = X_tr[["user_id", "product_id", "categoria", "precio"]].copy()
    t["is_high_rating"] = np.asarray(y_tr["is_high_rating"])
    t["is_conversion"] = np.asarray(y_tr["is_conversion"])

    g_high = float(t["is_high_rating"].mean())
    g_conv = float(t["is_conversion"].mean())
    g_price = float(t["precio"].mean())

    u = t.groupby("user_id").agg(
        u_interacciones=("product_id", "count"),
        u_sum_high=("is_high_rating", "sum"),
        u_sum_conv=("is_conversion", "sum"),
        u_precio_promedio=("precio", "mean"),
    )
    u["u_tasa_high"] = (u["u_sum_high"] + M_USER * g_high) / (u["u_interacciones"] + M_USER)
    u["u_tasa_conv"] = (u["u_sum_conv"] + M_USER * g_conv) / (u["u_interacciones"] + M_USER)
    u = u[["u_interacciones", "u_tasa_high", "u_tasa_conv", "u_precio_promedio"]].reset_index()

    uc = t.groupby(["user_id", "categoria"]).size().rename("uc").reset_index()
    uc = uc.merge(t.groupby("user_id").size().rename("ut").reset_index(), on="user_id")
    uc["u_afinidad_categoria"] = uc["uc"] / uc["ut"]
    uc = uc[["user_id", "categoria", "u_afinidad_categoria"]]

    p = t.groupby("product_id").agg(
        p_popularidad=("user_id", "count"),
        p_sum_high=("is_high_rating", "sum"),
        p_sum_conv=("is_conversion", "sum"),
    )
    p["p_tasa_high"] = (p["p_sum_high"] + M_PROD * g_high) / (p["p_popularidad"] + M_PROD)
    p["p_tasa_conv"] = (p["p_sum_conv"] + M_PROD * g_conv) / (p["p_popularidad"] + M_PROD)
    p = p[["p_popularidad", "p_tasa_high", "p_tasa_conv"]].reset_index()

    return {
        "user_stats": u,
        "user_cat_stats": uc,
        "prod_stats": p,
        "defaults": {
            "u_interacciones": 0.0,
            "u_tasa_high": g_high,
            "u_tasa_conv": g_conv,
            "u_precio_promedio": g_price,
            "u_afinidad_categoria": 1.0 / t["categoria"].nunique(),
            "p_popularidad": 0.0,
            "p_tasa_high": g_high,
            "p_tasa_conv": g_conv,
        },
    }


def aplicar_perfiles(df_in: pd.DataFrame, perfiles: dict) -> pd.DataFrame:
    """Une los perfiles a cada fila (user_id, product_id) y quita los IDs crudos."""
    out = df_in.reset_index(drop=True).copy()
    out = out.merge(perfiles["user_stats"], on="user_id", how="left")
    out = out.merge(perfiles["user_cat_stats"], on=["user_id", "categoria"], how="left")
    out = out.merge(perfiles["prod_stats"], on="product_id", how="left")
    for col, val in perfiles["defaults"].items():
        out[col] = out[col].fillna(val)
    out["ratio_precio_usuario"] = out["precio"] / (out["u_precio_promedio"] + 1.0)
    return out.drop(columns=["user_id", "product_id"])


def features_train_oof(X_tr: pd.DataFrame, y_tr: pd.DataFrame, n_splits: int = 5, seed: int = 42) -> pd.DataFrame:
    """
    Features de entrenamiento SIN fuga de la etiqueta.

    Las tasas que usan la etiqueta (TARGET_ENCODED) se calculan fuera de
    pliegue: cada fila recibe la tasa estimada con los otros k-1 pliegues,
    igual que en producción, donde la interacción a predecir todavía no existe.
    El resto de las columnas (conteos, precio promedio, afinidad por categoría)
    no usa la etiqueta y se calcula con todo el set de entrenamiento.
    """
    X_tr = X_tr.reset_index(drop=True)
    y_tr = y_tr.reset_index(drop=True)
    base = aplicar_perfiles(X_tr, construir_perfiles(X_tr, y_tr))

    rng = np.random.default_rng(seed)
    folds = rng.integers(0, n_splits, size=len(X_tr))
    for k in range(n_splits):
        tr, va = folds != k, folds == k
        perf_k = construir_perfiles(X_tr[tr], y_tr[tr])
        feat_k = aplicar_perfiles(X_tr[va], perf_k)
        base.loc[va, TARGET_ENCODED] = feat_k[TARGET_ENCODED].to_numpy()
    return base


# --------------------------------------------------------------------------- #
# Preprocesador portable (recorte IQR + RobustScaler + One-Hot) en numpy puro
# --------------------------------------------------------------------------- #
@dataclass
class Preprocesador:
    num_cols: list = field(default_factory=lambda: list(NUM_COLS))
    cat_cols: list = field(default_factory=lambda: list(CAT_COLS))
    limites_iqr: dict = field(default_factory=dict)
    centro: dict = field(default_factory=dict)
    escala: dict = field(default_factory=dict)
    categorias: dict = field(default_factory=dict)

    def fit(self, df: pd.DataFrame) -> "Preprocesador":
        for c in self.num_cols:
            q1, q3 = df[c].quantile([0.25, 0.75])
            iqr = q3 - q1
            if iqr > 0:
                self.limites_iqr[c] = [float(q1 - 1.5 * iqr), float(q3 + 1.5 * iqr)]
        clipped = self._clip(df)
        for c in self.num_cols:
            q1, med, q3 = clipped[c].quantile([0.25, 0.5, 0.75])
            self.centro[c] = float(med)
            self.escala[c] = float(q3 - q1) if q3 - q1 > 0 else 1.0
        for c in self.cat_cols:
            self.categorias[c] = sorted(df[c].astype(str).unique().tolist())
        return self

    def _clip(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        for c, (lo, hi) in self.limites_iqr.items():
            out[c] = out[c].clip(lower=lo, upper=hi)
        return out

    def transform(self, df: pd.DataFrame) -> np.ndarray:
        d = self._clip(df)
        num = np.column_stack(
            [(d[c].astype(float).to_numpy() - self.centro[c]) / self.escala[c] for c in self.num_cols]
        )
        cats = [
            (d[c].astype(str).to_numpy()[:, None] == np.array(self.categorias[c])[None, :]).astype(float)
            for c in self.cat_cols
        ]
        return np.hstack([num] + cats).astype(np.float32)

    @property
    def feature_names(self) -> list:
        return self.num_cols + [f"{c}={v}" for c in self.cat_cols for v in self.categorias[c]]

    def to_dict(self) -> dict:
        return {
            "num_cols": self.num_cols,
            "cat_cols": self.cat_cols,
            "limites_iqr": self.limites_iqr,
            "centro": self.centro,
            "escala": self.escala,
            "categorias": self.categorias,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Preprocesador":
        return cls(**d)


# --------------------------------------------------------------------------- #
# Guardado / carga de artefactos de serving (formatos abiertos: CSV + JSON)
# --------------------------------------------------------------------------- #
def guardar_artefactos_serving(dir_out, perfiles: dict, prep: Preprocesador, catalogo: pd.DataFrame, extra_meta: dict):
    d = Path(dir_out)
    d.mkdir(parents=True, exist_ok=True)
    perfiles["user_stats"].to_csv(d / "user_stats.csv", index=False)
    perfiles["user_cat_stats"].to_csv(d / "user_cat_stats.csv", index=False)
    perfiles["prod_stats"].to_csv(d / "prod_stats.csv", index=False)
    catalogo.to_csv(d / "catalogo_productos.csv", index=False)
    meta = {"defaults": perfiles["defaults"], "preprocesador": prep.to_dict(), "targets": TARGETS, **extra_meta}
    (d / "metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")


def cargar_artefactos_serving(dir_in) -> tuple[dict, Preprocesador, pd.DataFrame, dict]:
    d = Path(dir_in)
    meta = json.loads((d / "metadata.json").read_text(encoding="utf-8"))
    perfiles = {
        "user_stats": pd.read_csv(d / "user_stats.csv"),
        "user_cat_stats": pd.read_csv(d / "user_cat_stats.csv"),
        "prod_stats": pd.read_csv(d / "prod_stats.csv"),
        "defaults": meta["defaults"],
    }
    prep = Preprocesador.from_dict(meta["preprocesador"])
    catalogo = pd.read_csv(d / "catalogo_productos.csv")
    return perfiles, prep, catalogo, meta

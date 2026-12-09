"""
Puerta de calidad del modelo (quality gate) del pipeline CI/CD: un modelo solo se despliega
si sus métricas en test no empeoran respecto de los mínimos acordados para ShopFast.

Lee artifacts/serving/metrics.json (lo genera el notebook al entrenar) y verifica:
  * existe el SavedModel en artifacts/model/1/ (formato que exige TF Serving);
  * AUC de is_high_rating >= 0,62 y lift@10 % >= 2,0 (el Top-10 debe concentrar afinidad);
  * AUC de is_conversion >= 0,54 y recall con umbral ajustado >= 0,40 (no repetir el recall 0 % de EP2).

    python sagemaker/validar_modelo.py          # código 0 = aprobado, 1 = rechazado
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MINIMOS = {
    "is_high_rating": {"auc": 0.62, "lift@10%": 2.0, "recall": 0.40},
    "is_conversion": {"auc": 0.54, "recall": 0.40},
}


def evaluar(metricas: dict) -> list[str]:
    fallas = []
    filas = {m["etiqueta"]: m for m in metricas["metricas_test"] if "ajustado" in str(m.get("umbral", ""))}
    for etiqueta, minimos in MINIMOS.items():
        fila = filas.get(etiqueta)
        if fila is None:
            fallas.append(f"{etiqueta}: no hay métricas con umbral ajustado")
            continue
        for k, v in minimos.items():
            obtenido = fila.get(k)
            estado = "OK " if obtenido is not None and obtenido >= v else "BAJO"
            print(f"  [{estado}] {etiqueta:<15} {k:<9} {obtenido!s:<8} (mínimo {v})")
            if estado == "BAJO":
                fallas.append(f"{etiqueta}.{k}={obtenido} < {v}")
    return fallas


def main():
    fallas = []
    if not (REPO / "artifacts/model/1/saved_model.pb").exists():
        fallas.append("falta artifacts/model/1/saved_model.pb")
    metricas = json.loads((REPO / "artifacts/serving/metrics.json").read_text(encoding="utf-8"))
    print(f"Modelo entrenado el {metricas.get('fecha_entrenamiento')} con {metricas['dataset']['filas']:,} filas")
    fallas += evaluar(metricas)
    if fallas:
        print("RECHAZADO:", "; ".join(fallas))
        sys.exit(1)
    print("APROBADO: el modelo cumple la puerta de calidad")


if __name__ == "__main__":
    main()

"""
Prueba rápida del endpoint de SageMaker (evidencia para el informe).

1. Envía una matriz de features válida y muestra la respuesta cruda de TF Serving.
2. Mide la latencia de N invocaciones (p50, p95, p99).
3. Genera un Top-10 real con el mismo motor que usa la API.

    python sagemaker/smoke_test.py --endpoint-name shopfast-endpoint --n 100
"""
import argparse
import json
import sys
import time
from pathlib import Path

import boto3
import numpy as np

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from shopfast.recommender import Recomendador, SageMakerPredictor  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint-name", default="shopfast-endpoint")
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--artifacts", default=str(REPO / "artifacts" / "serving"))
    args = ap.parse_args()

    reco = Recomendador(args.artifacts, SageMakerPredictor(args.endpoint_name, args.region))
    rt = boto3.client("sagemaker-runtime", region_name=args.region)

    # 1) Invocación cruda: 3 pares cliente-producto
    user = reco.usuarios_ejemplo(1)[0]
    cand = reco.catalogo.head(3).copy()
    cand["user_id"], cand["hora_dia"], cand["dia_semana"] = user, 20, 4
    X = reco.prep.transform(reco._features(cand))
    body = json.dumps({"instances": np.round(X, 5).tolist()})
    resp = rt.invoke_endpoint(EndpointName=args.endpoint_name, ContentType="application/json", Body=body)
    print("Solicitud (1 fila):", json.dumps({"instances": np.round(X[:1], 3).tolist()}))
    print("Respuesta:", resp["Body"].read().decode())

    # 2) Latencia de invocaciones de 1 fila
    lat = []
    for _ in range(args.n):
        t0 = time.perf_counter()
        rt.invoke_endpoint(EndpointName=args.endpoint_name, ContentType="application/json",
                           Body=json.dumps({"instances": np.round(X[:1], 5).tolist()}))["Body"].read()
        lat.append((time.perf_counter() - t0) * 1000)
    p50, p95, p99 = np.percentile(lat, [50, 95, 99])
    print(f"\nLatencia endpoint ({args.n} invocaciones de 1 fila): p50={p50:.1f} ms  p95={p95:.1f} ms  p99={p99:.1f} ms")

    # 3) Top-10 completo (2.500 candidatos en una sola invocación)
    t0 = time.perf_counter()
    res = reco.recomendar(user, top_n=10, hora_dia=20, dia_semana=4)
    print(f"\nTop-10 para {user} en {(time.perf_counter() - t0) * 1000:.0f} ms ({res['candidatos_evaluados']} candidatos):")
    for r in res["recomendaciones"]:
        print(f"  {r['posicion']:>2}. {r['product_id']}  {r['categoria']:<26} ${r['precio']:>8.2f}  "
              f"afinidad={r['prob_alta_afinidad']:.3f}  conversión={r['prob_conversion']:.3f}  → {r['decision']}")


if __name__ == "__main__":
    main()

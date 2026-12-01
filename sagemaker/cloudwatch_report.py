"""
Descarga métricas de CloudWatch del endpoint y genera evidencias para el informe:
  docs/evidencias/cloudwatch_<endpoint>.csv
  docs/evidencias/cloudwatch_<endpoint>.png

Métricas: Invocations, ModelLatency y OverheadLatency (p50/p95/p99),
errores 4XX/5XX, CPUUtilization y MemoryUtilization.

    python sagemaker/cloudwatch_report.py --endpoint-name shopfast-endpoint --horas 3
"""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import pandas as pd

REPO = Path(__file__).resolve().parents[1]


def serie(cw, ns, metric, dims, inicio, fin, periodo, stat=None, ext=None):
    kw = dict(Namespace=ns, MetricName=metric, Dimensions=dims, StartTime=inicio, EndTime=fin, Period=periodo)
    kw.update({"Statistics": [stat]} if stat else {"ExtendedStatistics": [ext]})
    pts = cw.get_metric_statistics(**kw)["Datapoints"]
    if not pts:
        return pd.Series(dtype=float, name=f"{metric}_{stat or ext}")
    s = pd.Series({p["Timestamp"]: (p.get(stat) if stat else p["ExtendedStatistics"][ext]) for p in pts})
    return s.sort_index().rename(f"{metric}_{stat or ext}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint-name", default="shopfast-endpoint")
    ap.add_argument("--variant", default="AllTraffic")
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--horas", type=float, default=3)
    ap.add_argument("--periodo", type=int, default=60)
    args = ap.parse_args()

    cw = boto3.client("cloudwatch", region_name=args.region)
    fin = datetime.now(timezone.utc)
    inicio = fin - timedelta(hours=args.horas)
    dims = [{"Name": "EndpointName", "Value": args.endpoint_name}, {"Name": "VariantName", "Value": args.variant}]

    cols = [
        serie(cw, "AWS/SageMaker", "Invocations", dims, inicio, fin, args.periodo, stat="Sum"),
        serie(cw, "AWS/SageMaker", "Invocation4XXErrors", dims, inicio, fin, args.periodo, stat="Sum"),
        serie(cw, "AWS/SageMaker", "Invocation5XXErrors", dims, inicio, fin, args.periodo, stat="Sum"),
    ]
    for p in ("p50", "p95", "p99"):
        cols.append(serie(cw, "AWS/SageMaker", "ModelLatency", dims, inicio, fin, args.periodo, ext=p))
    cols.append(serie(cw, "AWS/SageMaker", "OverheadLatency", dims, inicio, fin, args.periodo, ext="p95"))
    cols.append(serie(cw, "/aws/sagemaker/Endpoints", "CPUUtilization", dims, inicio, fin, args.periodo, stat="Average"))
    cols.append(serie(cw, "/aws/sagemaker/Endpoints", "MemoryUtilization", dims, inicio, fin, args.periodo, stat="Average"))

    df = pd.concat(cols, axis=1)
    # ModelLatency viene en microsegundos: convertir a ms
    for c in df.columns:
        if "Latency" in c:
            df[c] = df[c] / 1000.0
    out = REPO / "docs" / "evidencias"
    out.mkdir(parents=True, exist_ok=True)
    csv = out / f"cloudwatch_{args.endpoint_name}.csv"
    df.to_csv(csv)

    if df.empty:
        print("Sin datos todavía. Invoque el endpoint (smoke_test o Locust) y espere 1-2 minutos.")
        return

    total = df["Invocations_Sum"].sum()
    errores = df[["Invocation4XXErrors_Sum", "Invocation5XXErrors_Sum"]].sum().sum()
    print(f"Invocaciones totales: {total:.0f} | errores: {errores:.0f} ({(errores / total * 100 if total else 0):.2f} %)")
    print(f"Throughput máx: {df['Invocations_Sum'].max() / args.periodo:.1f} inv/s")
    for p in ("p50", "p95", "p99"):
        col = f"ModelLatency_{p}"
        if col in df:
            print(f"ModelLatency {p}: mediana de periodos = {df[col].median():.1f} ms | máx = {df[col].max():.1f} ms")
    print("CPU promedio:", round(df["CPUUtilization_Average"].mean(), 1), "%")

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(3, 1, figsize=(11, 9), sharex=True)
    df[["Invocations_Sum"]].plot(ax=axes[0], title="Invocaciones por minuto")
    df[[c for c in df.columns if c.startswith("ModelLatency")]].plot(ax=axes[1], title="ModelLatency (ms)")
    df[["CPUUtilization_Average", "MemoryUtilization_Average"]].plot(ax=axes[2], title="Uso de recursos (%)")
    for ax in axes:
        ax.grid(True)
    plt.tight_layout()
    png = out / f"cloudwatch_{args.endpoint_name}.png"
    plt.savefig(png, dpi=140)
    print("Evidencias guardadas en", csv, "y", png)


if __name__ == "__main__":
    main()

"""
Resume el CSV de Locust en una tabla lista para el informe (Markdown).

    python load_tests/resumen.py docs/evidencias/locust_stats.csv
"""
import sys

import pandas as pd

ruta = sys.argv[1] if len(sys.argv) > 1 else "docs/evidencias/locust_stats.csv"
df = pd.read_csv(ruta)
df["Tasa error (%)"] = (df["Failure Count"] / df["Request Count"].clip(lower=1) * 100).round(2)
cols = {"Name": "Endpoint", "Request Count": "Solicitudes", "Requests/s": "Throughput (req/s)",
        "50%": "p50 (ms)", "95%": "p95 (ms)", "99%": "p99 (ms)", "Max Response Time": "Máx (ms)",
        "Tasa error (%)": "Tasa error (%)"}
tabla = df[list(cols)].rename(columns=cols)
tabla["Throughput (req/s)"] = tabla["Throughput (req/s)"].round(1)
print(tabla.to_markdown(index=False))

tot = df[df["Name"] == "Aggregated"].iloc[0]
rnf = 500  # requisito de latencia del caso ShopFast (ms)
print(f"\nTotal: {int(tot['Request Count'])} solicitudes · {tot['Requests/s']:.1f} req/s · "
      f"p95 = {tot['95%']} ms · p99 = {tot['99%']} ms · errores = {tot['Failure Count']}")
print(f"¿Cumple p95 < {rnf} ms? {'SÍ' if tot['95%'] < rnf else 'NO'}")

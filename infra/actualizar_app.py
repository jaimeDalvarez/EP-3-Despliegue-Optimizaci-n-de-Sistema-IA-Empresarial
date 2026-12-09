"""
Despliegue continuo de la capa de aplicación (API, worker, dashboard, Caddy) en la EC2,
sin SSH, con AWS Systems Manager Run Command. Lo usa el job "desplegar" del pipeline
de GitHub Actions y también se puede ejecutar a mano.

Cada despliegue es una *release* inmutable en S3, identificada por el SHA del commit:

    s3://sagemaker-<region>-<cuenta>/shopfast/app/releases/<version>.zip
    s3://.../shopfast/app/current      → versión en producción
    s3://.../shopfast/app/previous     → versión anterior (destino del rollback)

Pasos: 1) empaqueta y sube la release; 2) en la EC2 descarga, fija APP_VERSION en .env
y reconstruye los contenedores; 3) health check local: /health debe responder con la
versión nueva en menos de 3 minutos; 4) smoke test público por HTTPS (opcional, con
--smoke y la variable SHOPFAST_API_KEY). Si el paso 3 o el 4 fallan, vuelve
automáticamente a la release anterior y termina con código 1 (el pipeline queda en rojo).

    python infra/actualizar_app.py --version $(git rev-parse --short HEAD) --smoke
    python infra/actualizar_app.py --rollback        # vuelve a la versión anterior
    python infra/actualizar_app.py --servicios api   # reconstruye solo la API
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lanzar_ec2 import empaquetar  # noqa: E402

PREFIJO = "shopfast/app"


def leer(s3, bucket: str, clave: str) -> str | None:
    try:
        return s3.get_object(Bucket=bucket, Key=f"{PREFIJO}/{clave}")["Body"].read().decode().strip()
    except ClientError:
        return None


def escribir(s3, bucket: str, clave: str, valor: str):
    s3.put_object(Bucket=bucket, Key=f"{PREFIJO}/{clave}", Body=valor.encode())


def comandos_despliegue(bucket: str, region: str, version: str, servicios: str) -> list[str]:
    url = f"s3://{bucket}/{PREFIJO}/releases/{version}.zip"
    return [
        "set -e",
        "cd /opt/shopfast",
        f"aws s3 cp {url} release.zip --region {region} --only-show-errors",
        "unzip -o -q release.zip",
        # La versión viaja en .env: la API la devuelve en /health y así se comprueba que quedó activa
        f"grep -q '^APP_VERSION=' .env && sed -i 's/^APP_VERSION=.*/APP_VERSION={version}/' .env "
        f"|| echo 'APP_VERSION={version}' >> .env",
        "grep -q '^CW_METRICS=' .env || echo 'CW_METRICS=1' >> .env",
        f"docker compose up -d --build --remove-orphans {servicios}".strip(),
        # Health check: hasta 36 intentos x 5 s = 3 minutos
        "for i in $(seq 1 36); do "
        f"  if curl -fsS localhost:8000/health | grep -q '\"version\":\"{version}\"'; then echo HEALTH_OK; break; fi; "
        "  sleep 5; done",
        f"curl -fsS localhost:8000/health | grep -q '\"version\":\"{version}\"'",
        "docker compose ps --format '{{.Service}}: {{.Status}}'",
        "docker image prune -f >/dev/null",
    ]


def ejecutar_ssm(ssm, instancia: str, comandos: list[str], timeout: int = 900) -> bool:
    cid = ssm.send_command(InstanceIds=[instancia], DocumentName="AWS-RunShellScript",
                           Parameters={"commands": comandos}, TimeoutSeconds=timeout)["Command"]["CommandId"]
    print("Comando SSM:", cid, "en", instancia)
    time.sleep(3)
    while True:
        try:
            r = ssm.get_command_invocation(CommandId=cid, InstanceId=instancia)
        except ClientError as e:  # InvocationDoesNotExist durante los primeros segundos
            if "InvocationDoesNotExist" not in str(e):
                raise
            time.sleep(3)
            continue
        if r["Status"] not in ("Pending", "InProgress", "Delayed"):
            print("Estado:", r["Status"])
            print(r["StandardOutputContent"][-2500:])
            if r["StandardErrorContent"].strip():
                print("stderr:", r["StandardErrorContent"][-1500:])
            return r["Status"] == "Success"
        time.sleep(10)


def smoke_publico(ip: str, version: str, intentos: int = 6) -> bool:
    """Prueba de humo desde fuera de AWS, por HTTPS y con certificado válido (como un cliente real)."""
    base = f"https://api.{ip.replace('.', '-')}.sslip.io"
    clave = os.getenv("SHOPFAST_API_KEY", "")
    for i in range(intentos):
        try:
            with urllib.request.urlopen(f"{base}/health", timeout=10) as r:  # nosec B310
                salud = json.loads(r.read())
            assert salud.get("version") == version, f"versión servida {salud.get('version')} != {version}"
            if clave:
                req = urllib.request.Request(f"{base}/v1/recomendaciones/USR_04235?top_n=3",
                                             headers={"X-API-Key": clave})
                with urllib.request.urlopen(req, timeout=15) as r:  # nosec B310
                    reco = json.loads(r.read())
                assert len(reco["recomendaciones"]) == 3, "el Top-3 no trae 3 productos"
                print(f"Smoke OK: {base} · versión {version} · top1 {reco['recomendaciones'][0]['product_id']} "
                      f"· {reco['latencia_ms']} ms")
            else:
                print(f"Smoke OK (solo /health; defina SHOPFAST_API_KEY para probar una recomendación): {base}")
            return True
        except Exception as e:  # noqa: BLE001
            print(f"  intento {i + 1}/{intentos}: {e}")
            time.sleep(10)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--version", default=time.strftime("%Y%m%d-%H%M%S"), help="Normalmente el SHA corto del commit")
    ap.add_argument("--servicios", default="", help="Ej: 'api dashboard'. Vacío = todos")
    ap.add_argument("--rollback", action="store_true", help="Redespliega la versión anterior")
    ap.add_argument("--smoke", action="store_true", help="Prueba de humo pública por HTTPS después del despliegue")
    args = ap.parse_args()

    s = boto3.Session(region_name=args.region)
    cuenta = s.client("sts").get_caller_identity()["Account"]
    bucket = f"sagemaker-{args.region}-{cuenta}"
    ec2, ssm, s3 = s.client("ec2"), s.client("ssm"), s.client("s3")

    inst = ec2.describe_instances(Filters=[{"Name": "tag:Name", "Values": ["shopfast-app"]},
                                           {"Name": "instance-state-name", "Values": ["running"]}])
    instancias = [i for r in inst["Reservations"] for i in r["Instances"]]
    if not instancias:
        sys.exit("No hay una EC2 'shopfast-app' en ejecución. Lance una con infra/lanzar_ec2.py.")
    instancia, ip = instancias[0]["InstanceId"], instancias[0].get("PublicIpAddress", "")

    actual, anterior = leer(s3, bucket, "current"), leer(s3, bucket, "previous")
    if args.rollback:
        if not anterior:
            sys.exit("No hay versión anterior registrada.")
        version = anterior
        print(f"ROLLBACK: {actual} → {version}")
    else:
        version = args.version
        with tempfile.TemporaryDirectory() as tmp:
            z = empaquetar(Path(tmp) / "release.zip")
            s3.upload_file(str(z), bucket, f"{PREFIJO}/releases/{version}.zip")
        print(f"Release {version} subida a s3://{bucket}/{PREFIJO}/releases/ (en producción: {actual})")

    ok = ejecutar_ssm(ssm, instancia, comandos_despliegue(bucket, args.region, version, args.servicios))
    if ok and args.smoke and ip:
        ok = smoke_publico(ip, version)

    if ok:
        if not args.rollback and version != actual:
            if actual:
                escribir(s3, bucket, "previous", actual)
            escribir(s3, bucket, "current", version)
        print(f"\nDESPLIEGUE OK · versión {version} · https://api.{ip.replace('.', '-')}.sslip.io/docs")
        return

    print(f"\nDESPLIEGUE FALLIDO · versión {version}")
    if not args.rollback and actual and actual != version:
        print(f"Rollback automático a {actual}...")
        ok_rb = ejecutar_ssm(ssm, instancia, comandos_despliegue(bucket, args.region, actual, ""))
        print("Rollback", "OK" if ok_rb else "FALLIDO: revisar la EC2 a mano")
    sys.exit(1)


if __name__ == "__main__":
    main()

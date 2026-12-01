"""
Actualiza el código de la EC2 de la aplicación sin SSH (AWS Systems Manager Run Command):
vuelve a empaquetar el repositorio, lo sube a S3 y en la EC2 descarga, descomprime y
reconstruye los contenedores (conserva el .env existente).

    python infra/actualizar_app.py                 # busca la instancia con Name=shopfast-app
    python infra/actualizar_app.py --servicios api # reconstruye solo la API
"""
import argparse
import sys
import time
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lanzar_ec2 import empaquetar  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--servicios", default="", help="Ej: 'api dashboard'. Vacío = todos")
    args = ap.parse_args()

    s = boto3.Session(region_name=args.region)
    cuenta = s.client("sts").get_caller_identity()["Account"]
    bucket = f"sagemaker-{args.region}-{cuenta}"
    ec2, ssm = s.client("ec2"), s.client("ssm")

    inst = ec2.describe_instances(Filters=[{"Name": "tag:Name", "Values": ["shopfast-app"]},
                                           {"Name": "instance-state-name", "Values": ["running"]}])
    ids = [i["InstanceId"] for r in inst["Reservations"] for i in r["Instances"]]
    if not ids:
        sys.exit("No hay una EC2 'shopfast-app' en ejecución.")

    z = empaquetar(Path("/tmp/shopfast_app.zip"))
    s.client("s3").upload_file(str(z), bucket, "shopfast/app/shopfast_app.zip")
    cmds = [
        "cd /opt/shopfast",
        f"aws s3 cp s3://{bucket}/shopfast/app/shopfast_app.zip . --region {args.region}",
        "unzip -o -q shopfast_app.zip",
        f"docker compose up -d --build {args.servicios}".strip(),
        "docker compose ps",
    ]
    cid = ssm.send_command(InstanceIds=ids, DocumentName="AWS-RunShellScript",
                           Parameters={"commands": cmds}, TimeoutSeconds=900)["Command"]["CommandId"]
    print("Comando SSM:", cid, "en", ids[0])
    while True:
        time.sleep(10)
        r = ssm.get_command_invocation(CommandId=cid, InstanceId=ids[0])
        if r["Status"] not in ("Pending", "InProgress", "Delayed"):
            print(r["Status"])
            print(r["StandardOutputContent"][-2000:])
            print(r["StandardErrorContent"][-1000:])
            break


if __name__ == "__main__":
    main()

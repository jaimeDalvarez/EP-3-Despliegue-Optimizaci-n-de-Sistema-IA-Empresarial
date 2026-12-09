"""
Lanza la EC2 de la aplicación (API + dashboard + RabbitMQ + worker + Caddy) desde
SageMaker Studio, sin pasar por la consola.

1. Empaqueta el repositorio (con los artefactos recién entrenados, sin el dataset) y lo sube a S3.
2. Genera un .env con claves aleatorias (lo sube a S3 privado y lo guarda en infra/.env.generado).
3. Crea el security group (22, 80, 443) y lanza una t3.medium con LabInstanceProfile.
   El "user data" instala Docker, descarga el código y ejecuta docker compose.

    python infra/lanzar_ec2.py
"""
import argparse
import secrets
import tempfile
import zipfile
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

REPO = Path(__file__).resolve().parents[1]
EXCLUIR = {"data", ".git", ".github", ".ipynb_checkpoints", "__pycache__", ".pytest_cache", "docs", "load_tests", "tests"}


def empaquetar(destino: Path):
    with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED) as z:
        for p in REPO.rglob("*"):
            rel = p.relative_to(REPO)
            if p.is_dir() or set(rel.parts) & EXCLUIR or p.suffix in {".gz", ".zip"} or rel.name in {".env", ".env.generado"}:
                continue
            z.write(p, rel)
    return destino


def generar_env(endpoint: str, region: str) -> tuple[str, dict]:
    c = {k: secrets.token_urlsafe(18) for k in ("dash", "postman", "locust", "dashpass", "rabbit")}
    env = f"""DOMINIO=localhost
PREDICTOR=sagemaker
SAGEMAKER_ENDPOINT={endpoint}
AWS_REGION={region}
API_KEYS={c['dash']}:600,{c['postman']},{c['locust']}:100000
RATE_LIMIT_PER_MIN=100
DASHBOARD_API_KEY={c['dash']}
DASHBOARD_PASSWORD={c['dashpass']}
RABBITMQ_USER=shopfast
RABBITMQ_PASS={c['rabbit']}
CW_METRICS=1
APP_VERSION=inicial
"""
    return env, c


USER_DATA = """#!/bin/bash
exec > /var/log/shopfast-setup.log 2>&1
set -x
dnf install -y docker git unzip
systemctl enable --now docker
usermod -aG docker ec2-user
ARCH=$(uname -m)
mkdir -p /usr/local/lib/docker/cli-plugins
curl -fsSL "https://github.com/docker/compose/releases/latest/download/docker-compose-linux-${{ARCH}}" -o /usr/local/lib/docker/cli-plugins/docker-compose
BXV=$(curl -fsSL https://api.github.com/repos/docker/buildx/releases/latest | grep -m1 '"tag_name"' | cut -d'"' -f4)
curl -fsSL "https://github.com/docker/buildx/releases/download/${{BXV}}/buildx-${{BXV}}.linux-amd64" -o /usr/local/lib/docker/cli-plugins/docker-buildx
chmod +x /usr/local/lib/docker/cli-plugins/*
mkdir -p /opt/shopfast && cd /opt/shopfast
aws s3 cp s3://{bucket}/shopfast/app/shopfast_app.zip . --region {region}
aws s3 cp s3://{bucket}/shopfast/app/env .env --region {region}
unzip -o shopfast_app.zip
chown -R ec2-user:ec2-user /opt/shopfast
bash infra/actualizar_dominio.sh
echo LISTO
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--endpoint-name", default="shopfast-endpoint")
    ap.add_argument("--instance-type", default="t3.medium")
    ap.add_argument("--key-name", default="vockey")
    ap.add_argument("--profile", default="LabInstanceProfile")
    args = ap.parse_args()

    s = boto3.Session(region_name=args.region)
    cuenta = s.client("sts").get_caller_identity()["Account"]
    bucket = f"sagemaker-{args.region}-{cuenta}"
    s3, ec2, ssm = s.client("s3"), s.client("ec2"), s.client("ssm")

    # 1-2) código + .env a S3
    with tempfile.TemporaryDirectory() as tmp:
        z = empaquetar(Path(tmp) / "shopfast_app.zip")
        s3.upload_file(str(z), bucket, "shopfast/app/shopfast_app.zip")
    env, claves = generar_env(args.endpoint_name, args.region)
    s3.put_object(Bucket=bucket, Key="shopfast/app/env", Body=env.encode(), ServerSideEncryption="AES256")
    (REPO / "infra" / ".env.generado").write_text(env)
    print(f"Código y .env subidos a s3://{bucket}/shopfast/app/")

    # 3) red y seguridad
    vpc = ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}])["Vpcs"][0]["VpcId"]
    try:
        sg = ec2.create_security_group(GroupName="shopfast-app-sg", Description="ShopFast EP3: SSH, HTTP, HTTPS", VpcId=vpc)["GroupId"]
    except ClientError as e:
        if "Duplicate" not in str(e):
            raise
        sg = ec2.describe_security_groups(Filters=[{"Name": "group-name", "Values": ["shopfast-app-sg"]}])["SecurityGroups"][0]["GroupId"]
    for p, d in ((22, "SSH Learner Lab"), (80, "HTTP redirige a HTTPS"), (443, "HTTPS")):
        try:
            ec2.authorize_security_group_ingress(GroupId=sg, IpPermissions=[
                {"IpProtocol": "tcp", "FromPort": p, "ToPort": p, "IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": d}]}])
        except ClientError as e:
            if "Duplicate" not in str(e):
                raise

    ami = ssm.get_parameter(Name="/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64")["Parameter"]["Value"]
    kw = dict(
        ImageId=ami, InstanceType=args.instance_type, MinCount=1, MaxCount=1,
        SecurityGroupIds=[sg], IamInstanceProfile={"Name": args.profile},
        UserData=USER_DATA.format(bucket=bucket, region=args.region),
        BlockDeviceMappings=[{"DeviceName": "/dev/xvda", "Ebs": {"VolumeSize": 20, "VolumeType": "gp3"}}],
        MetadataOptions={"HttpTokens": "required", "HttpPutResponseHopLimit": 2, "HttpEndpoint": "enabled"},
        TagSpecifications=[{"ResourceType": "instance", "Tags": [{"Key": "Name", "Value": "shopfast-app"},
                                                                {"Key": "proyecto", "Value": "shopfast-ep3"}]}],
    )
    try:
        ec2.describe_key_pairs(KeyNames=[args.key_name])
        kw["KeyName"] = args.key_name
    except ClientError:
        print("Sin key pair", args.key_name, "- la instancia se lanza sin SSH (use EC2 Instance Connect si lo necesita)")
    inst = ec2.run_instances(**kw)["Instances"][0]["InstanceId"]
    print("Instancia:", inst, "- esperando IP pública...")
    ec2.get_waiter("instance_running").wait(InstanceIds=[inst])
    ip = ec2.describe_instances(InstanceIds=[inst])["Reservations"][0]["Instances"][0]["PublicIpAddress"]
    dom = ip.replace(".", "-") + ".sslip.io"
    print(f"""
IP pública: {ip}
En ~5-8 minutos (instala Docker y construye las imágenes):
  API / Swagger: https://api.{dom}/docs
  Dashboard:     https://dashboard.{dom}   (contraseña: {claves['dashpass']})
Clave API Postman: {claves['postman']}
Clave API Locust:  {claves['locust']}
Log de instalación: sudo tail -f /var/log/shopfast-setup.log (por SSH)
.env guardado en infra/.env.generado (no lo suba a GitHub)""")


if __name__ == "__main__":
    main()

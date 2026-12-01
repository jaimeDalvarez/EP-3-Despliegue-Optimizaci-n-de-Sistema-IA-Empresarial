"""
Despliega el modelo de ShopFast en un endpoint de tiempo real de AWS SageMaker.

Qué corrige respecto de la versión anterior:
  * TensorFlow Serving necesita un SavedModel dentro de una carpeta numérica
    (`1/saved_model.pb`). Antes se empaquetaba un `.keras`, por eso el
    contenedor fallaba con "no SavedModel bundles found!".
  * El `inference.py` anterior usaba model_fn/predict_fn, que el contenedor de
    TensorFlow Serving no usa. Ya no hace falta: el preprocesamiento vive en la
    API y el endpoint recibe la matriz de 21 features.
  * Usa boto3 directamente (API estable) en vez de ModelBuilder, cuyo
    comportamiento cambia entre versiones del SDK.

Uso (desde la raíz del repositorio, en SageMaker Studio):
    python sagemaker/deploy.py --endpoint-name shopfast-endpoint
"""
from __future__ import annotations

import argparse
import sys
import tarfile
import time
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

REPO = Path(__file__).resolve().parents[1]


def obtener_rol(region: str, rol: str | None) -> str:
    if rol:
        return rol
    try:  # dentro de SageMaker Studio
        import sagemaker  # noqa: F401
        try:
            from sagemaker.core.helper.session_helper import get_execution_role  # SDK v3
        except ImportError:
            from sagemaker import get_execution_role  # SDK v2
        return get_execution_role()
    except Exception:
        cuenta = boto3.client("sts", region_name=region).get_caller_identity()["Account"]
        return f"arn:aws:iam::{cuenta}:role/LabRole"  # rol estándar de AWS Academy


def obtener_imagen(region: str, tf_version: str | None, instance_type: str) -> str:
    """URI de la imagen oficial de TensorFlow Serving para SageMaker."""
    try:
        from sagemaker.core import image_uris  # SDK v3
    except ImportError:
        from sagemaker import image_uris  # SDK v2

    if tf_version is None:
        try:
            import tensorflow as tf
            tf_version = ".".join(tf.__version__.split(".")[:2])
        except ImportError:
            tf_version = "2.16"
    # Primero la misma versión con que se exportó el modelo; si no existe imagen, la más nueva disponible
    candidatas = [tf_version] + ["2.19", "2.18", "2.17", "2.16", "2.14"]
    for v in dict.fromkeys(candidatas):
        try:
            uri = image_uris.retrieve(framework="tensorflow", region=region, version=v,
                                      instance_type=instance_type, image_scope="inference")
            if v != tf_version:
                print(f"[aviso] No hay imagen de TF Serving {tf_version}; se usa {v}.")
            return uri
        except Exception:
            continue
    raise RuntimeError("No se encontró imagen de TensorFlow Serving. Pase --image-uri manualmente.")


def empaquetar(model_dir: Path, salida: Path) -> Path:
    if not (model_dir / "1" / "saved_model.pb").exists():
        sys.exit(f"No existe {model_dir}/1/saved_model.pb. Ejecute primero el notebook (sección 11).")
    with tarfile.open(salida, "w:gz") as tar:
        tar.add(model_dir / "1", arcname="1")   # la carpeta '1/' queda en la raíz del tar
    return salida


def borrar_si_existe(sm, endpoint_name: str):
    try:
        desc = sm.describe_endpoint(EndpointName=endpoint_name)
        cfg = desc["EndpointConfigName"]
        print(f"Borrando endpoint previo '{endpoint_name}' (config {cfg})...")
        sm.delete_endpoint(EndpointName=endpoint_name)
        sm.get_waiter("endpoint_deleted").wait(EndpointName=endpoint_name)
        try:
            modelos = [v["ModelName"] for v in sm.describe_endpoint_config(EndpointConfigName=cfg)["ProductionVariants"]]
            sm.delete_endpoint_config(EndpointConfigName=cfg)
            for m in modelos:
                sm.delete_model(ModelName=m)
        except ClientError:
            pass
    except ClientError as e:
        if "Could not find endpoint" not in str(e):
            raise


def imprimir_logs(region: str, endpoint_name: str, n: int = 40):
    logs = boto3.client("logs", region_name=region)
    grupo = f"/aws/sagemaker/Endpoints/{endpoint_name}"
    try:
        streams = logs.describe_log_streams(logGroupName=grupo, orderBy="LastEventTime", descending=True, limit=1)
        for s in streams["logStreams"]:
            ev = logs.get_log_events(logGroupName=grupo, logStreamName=s["logStreamName"], limit=n)
            print(f"\n--- Últimas líneas de {grupo} ---")
            for e in ev["events"]:
                print(e["message"])
    except ClientError as e:
        print("No se pudieron leer los logs:", e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint-name", default="shopfast-endpoint")
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--instance-type", default="ml.m5.large")
    ap.add_argument("--instance-count", type=int, default=1)
    ap.add_argument("--role-arn", default=None)
    ap.add_argument("--image-uri", default=None)
    ap.add_argument("--tf-version", default=None, help="Ej: 2.16. Por defecto, la versión local de TensorFlow")
    ap.add_argument("--model-dir", default=str(REPO / "artifacts" / "model"))
    ap.add_argument("--bucket", default=None, help="Por defecto, el bucket de SageMaker de la cuenta")
    ap.add_argument("--data-capture", action="store_true", help="Guarda en S3 una muestra de solicitudes/respuestas")
    args = ap.parse_args()

    region = args.region
    sess = boto3.Session(region_name=region)
    sm = sess.client("sagemaker")
    cuenta = sess.client("sts").get_caller_identity()["Account"]
    bucket = args.bucket or f"sagemaker-{region}-{cuenta}"
    s3 = sess.client("s3")
    try:
        s3.head_bucket(Bucket=bucket)
    except ClientError:
        print("Creando bucket", bucket)
        s3.create_bucket(Bucket=bucket)

    role = obtener_rol(region, args.role_arn)
    image = args.image_uri or obtener_imagen(region, args.tf_version, args.instance_type)
    version = time.strftime("%Y%m%d-%H%M%S")

    # 1) Empaquetar y subir el SavedModel
    tar_path = empaquetar(Path(args.model_dir), REPO / "model.tar.gz")
    key = f"shopfast/model/{version}/model.tar.gz"
    s3.upload_file(str(tar_path), bucket, key)
    model_uri = f"s3://{bucket}/{key}"
    print("Modelo subido a:", model_uri)
    print("Imagen:", image)
    print("Rol:", role)

    # 2) Modelo -> configuración -> endpoint (nombres versionados para poder hacer rollback)
    borrar_si_existe(sm, args.endpoint_name)
    model_name = f"shopfast-tf-{version}"
    sm.create_model(
        ModelName=model_name,
        ExecutionRoleArn=role,
        PrimaryContainer={"Image": image, "ModelDataUrl": model_uri,
                          "Environment": {"SAGEMAKER_TFS_NGINX_LOGLEVEL": "info"}},
        Tags=[{"Key": "proyecto", "Value": "shopfast-ep3"}],
    )
    cfg = {
        "EndpointConfigName": f"shopfast-cfg-{version}",
        "ProductionVariants": [{
            "VariantName": "AllTraffic",
            "ModelName": model_name,
            "InstanceType": args.instance_type,
            "InitialInstanceCount": args.instance_count,
            "InitialVariantWeight": 1.0,
        }],
        "Tags": [{"Key": "proyecto", "Value": "shopfast-ep3"}],
    }
    if args.data_capture:
        cfg["DataCaptureConfig"] = {
            "EnableCapture": True, "InitialSamplingPercentage": 20,
            "DestinationS3Uri": f"s3://{bucket}/shopfast/data-capture",
            "CaptureOptions": [{"CaptureMode": "Input"}, {"CaptureMode": "Output"}],
        }
    sm.create_endpoint_config(**cfg)
    sm.create_endpoint(EndpointName=args.endpoint_name, EndpointConfigName=cfg["EndpointConfigName"],
                       Tags=[{"Key": "proyecto", "Value": "shopfast-ep3"}])

    print(f"Creando endpoint '{args.endpoint_name}' (5-10 min)...")
    t0 = time.time()
    while True:
        st = sm.describe_endpoint(EndpointName=args.endpoint_name)
        estado = st["EndpointStatus"]
        print(f"  {int(time.time() - t0):>4d}s  {estado}")
        if estado == "InService":
            break
        if estado == "Failed":
            print("FALLÓ:", st.get("FailureReason"))
            imprimir_logs(region, args.endpoint_name)
            sys.exit(1)
        time.sleep(30)

    print(f"\nEndpoint listo: {args.endpoint_name}")
    print(f"ARN: {st['EndpointArn']}")
    print("Siguiente paso: python sagemaker/smoke_test.py --endpoint-name", args.endpoint_name)


if __name__ == "__main__":
    main()

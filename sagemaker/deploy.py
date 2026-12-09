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

Estrategias:
  * Primera vez (no existe el endpoint): lo crea.
  * --blue-green (la usa el pipeline CI/CD del modelo): si el endpoint ya existe, lo
    actualiza sin cortar el servicio. SageMaker levanta la flota nueva (green), le pasa
    el 100 % del tráfico y la observa durante el periodo de horneado (--horneado-s).
    Si en ese tiempo se dispara una de las alarmas de CloudWatch (latencia p95 o errores
    5XX, creadas por infra/monitoreo.py), vuelve solo a la flota anterior (blue).
  * Sin --blue-green: borra y recrea (útil en AWS Academy al empezar una sesión).

Uso (desde la raíz del repositorio, en SageMaker Studio o en GitHub Actions):
    python sagemaker/deploy.py --endpoint-name shopfast-endpoint
    python sagemaker/deploy.py --blue-green --horneado-s 300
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


ALARMAS_ROLLBACK = ["shopfast-endpoint-latencia-p95", "shopfast-endpoint-errores-5xx"]
DIM_ESCALADO = "sagemaker:variant:DesiredInstanceCount"


def existe_endpoint(sm, endpoint_name: str) -> bool:
    try:
        return sm.describe_endpoint(EndpointName=endpoint_name)["EndpointStatus"] in ("InService", "Updating")
    except ClientError:
        return False


def pausar_autoscaling(region: str, endpoint_name: str) -> dict | None:
    """Application Auto Scaling no permite actualizar un endpoint registrado: se guarda y se quita."""
    aas = boto3.client("application-autoscaling", region_name=region)
    rid = f"endpoint/{endpoint_name}/variant/AllTraffic"
    t = aas.describe_scalable_targets(ServiceNamespace="sagemaker", ResourceIds=[rid])["ScalableTargets"]
    if not t:
        return None
    pols = aas.describe_scaling_policies(ServiceNamespace="sagemaker", ResourceId=rid)["ScalingPolicies"]
    aas.deregister_scalable_target(ServiceNamespace="sagemaker", ResourceId=rid, ScalableDimension=DIM_ESCALADO)
    print(f"Auto-scaling pausado ({t[0]['MinCapacity']}-{t[0]['MaxCapacity']}) durante la actualización")
    return {"min": t[0]["MinCapacity"], "max": t[0]["MaxCapacity"], "politicas": pols, "rid": rid}


def reanudar_autoscaling(region: str, guardado: dict | None):
    if not guardado:
        return
    aas = boto3.client("application-autoscaling", region_name=region)
    aas.register_scalable_target(ServiceNamespace="sagemaker", ResourceId=guardado["rid"], ScalableDimension=DIM_ESCALADO,
                                 MinCapacity=guardado["min"], MaxCapacity=guardado["max"])
    for p in guardado["politicas"]:
        aas.put_scaling_policy(PolicyName=p["PolicyName"], ServiceNamespace="sagemaker", ResourceId=guardado["rid"],
                               ScalableDimension=DIM_ESCALADO, PolicyType=p["PolicyType"],
                               TargetTrackingScalingPolicyConfiguration=p["TargetTrackingScalingPolicyConfiguration"])
    print(f"Auto-scaling restaurado ({guardado['min']}-{guardado['max']})")


def alarmas_existentes(region: str) -> list[dict]:
    cw = boto3.client("cloudwatch", region_name=region)
    nombres = {a["AlarmName"] for a in cw.describe_alarms(AlarmNames=ALARMAS_ROLLBACK)["MetricAlarms"]}
    if len(nombres) < len(ALARMAS_ROLLBACK):
        print("Aviso: faltan alarmas para el rollback automático; ejecute infra/monitoreo.py antes.")
    return [{"AlarmName": n} for n in sorted(nombres)]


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
    ap.add_argument("--blue-green", action="store_true", help="Si el endpoint existe, actualiza sin cortar servicio")
    ap.add_argument("--horneado-s", type=int, default=300, help="Segundos de observación antes de retirar la flota anterior")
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
    actualizar = args.blue_green and existe_endpoint(sm, args.endpoint_name)
    if not actualizar:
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
    escalado = None
    if actualizar:
        escalado = pausar_autoscaling(region, args.endpoint_name)
        alarmas = alarmas_existentes(region)
        despliegue = {"BlueGreenUpdatePolicy": {
            "TrafficRoutingConfiguration": {"Type": "ALL_AT_ONCE", "WaitIntervalInSeconds": 0},
            "TerminationWaitInSeconds": args.horneado_s,
            "MaximumExecutionTimeoutInSeconds": 3600}}
        if alarmas:
            despliegue["AutoRollbackConfiguration"] = {"Alarms": alarmas}
        sm.update_endpoint(EndpointName=args.endpoint_name, EndpointConfigName=cfg["EndpointConfigName"],
                           DeploymentConfig=despliegue)
        print(f"Blue/green en curso: horneado {args.horneado_s} s, rollback con alarmas {[a['AlarmName'] for a in alarmas]}")
    else:
        sm.create_endpoint(EndpointName=args.endpoint_name, EndpointConfigName=cfg["EndpointConfigName"],
                           Tags=[{"Key": "proyecto", "Value": "shopfast-ep3"}])

    print(f"{'Actualizando' if actualizar else 'Creando'} endpoint '{args.endpoint_name}' (5-15 min)...")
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

    reanudar_autoscaling(region, escalado)
    if actualizar and st["EndpointConfigName"] != cfg["EndpointConfigName"]:
        # Una alarma se disparó durante el horneado: SageMaker volvió a la flota anterior
        print(f"ROLLBACK AUTOMÁTICO: el endpoint sigue con {st['EndpointConfigName']}.", st.get("FailureReason", ""))
        sys.exit(1)

    print(f"\nEndpoint listo: {args.endpoint_name} · configuración {st['EndpointConfigName']}")
    print(f"ARN: {st['EndpointArn']}")
    print("Siguiente paso: python sagemaker/smoke_test.py --endpoint-name", args.endpoint_name)


if __name__ == "__main__":
    main()

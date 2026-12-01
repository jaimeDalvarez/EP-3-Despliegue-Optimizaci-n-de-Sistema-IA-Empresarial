"""
Elimina el endpoint, sus configuraciones y modelos para no consumir crédito.
Ejecútelo al terminar cada sesión de AWS Academy; volver a desplegar toma ~8 min.

    python sagemaker/cleanup.py --endpoint-name shopfast-endpoint
"""
import argparse

import boto3
from botocore.exceptions import ClientError


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint-name", default="shopfast-endpoint")
    ap.add_argument("--region", default="us-east-1")
    args = ap.parse_args()

    sm = boto3.client("sagemaker", region_name=args.region)
    aas = boto3.client("application-autoscaling", region_name=args.region)
    try:
        aas.deregister_scalable_target(ServiceNamespace="sagemaker",
                                       ResourceId=f"endpoint/{args.endpoint_name}/variant/AllTraffic",
                                       ScalableDimension="sagemaker:variant:DesiredInstanceCount")
        print("Auto-scaling eliminado.")
    except ClientError:
        pass
    try:
        cfg = sm.describe_endpoint(EndpointName=args.endpoint_name)["EndpointConfigName"]
        sm.delete_endpoint(EndpointName=args.endpoint_name)
        print("Endpoint eliminado:", args.endpoint_name)
        sm.get_waiter("endpoint_deleted").wait(EndpointName=args.endpoint_name)
    except ClientError:
        cfg = None
        print("No había endpoint activo.")

    # Configs y modelos del proyecto (incluye versiones antiguas)
    for c in sm.list_endpoint_configs(NameContains="shopfast", MaxResults=100)["EndpointConfigs"]:
        name = c["EndpointConfigName"]
        try:
            modelos = [v["ModelName"] for v in sm.describe_endpoint_config(EndpointConfigName=name)["ProductionVariants"]]
            sm.delete_endpoint_config(EndpointConfigName=name)
            print("Config eliminada:", name)
            for m in modelos:
                try:
                    sm.delete_model(ModelName=m)
                    print("Modelo eliminado:", m)
                except ClientError:
                    pass
        except ClientError as e:
            print("No se pudo borrar", name, e)
    _ = cfg


if __name__ == "__main__":
    main()

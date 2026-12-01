"""
Configura auto-scaling del endpoint (Application Auto Scaling, target tracking).

Escala según invocaciones por instancia por minuto
(SageMakerVariantInvocationsPerInstance): si cada instancia recibe más de
--target solicitudes/min de forma sostenida, agrega instancias hasta --max.

    python sagemaker/autoscaling.py --endpoint-name shopfast-endpoint --min 1 --max 3 --target 70

Nota AWS Academy: si el rol LabRole no permite Application Auto Scaling, el
script lo informa; documente la política igualmente en el informe.
"""
import argparse
import json

import boto3
from botocore.exceptions import ClientError


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint-name", default="shopfast-endpoint")
    ap.add_argument("--variant", default="AllTraffic")
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--min", type=int, default=1)
    ap.add_argument("--max", type=int, default=3)
    ap.add_argument("--target", type=float, default=70.0, help="Invocaciones por instancia por minuto")
    ap.add_argument("--eliminar", action="store_true", help="Quita la política y el registro")
    args = ap.parse_args()

    aas = boto3.client("application-autoscaling", region_name=args.region)
    resource_id = f"endpoint/{args.endpoint_name}/variant/{args.variant}"
    dim = "sagemaker:variant:DesiredInstanceCount"

    try:
        if args.eliminar:
            aas.deregister_scalable_target(ServiceNamespace="sagemaker", ResourceId=resource_id, ScalableDimension=dim)
            print("Auto-scaling eliminado.")
            return

        aas.register_scalable_target(ServiceNamespace="sagemaker", ResourceId=resource_id,
                                     ScalableDimension=dim, MinCapacity=args.min, MaxCapacity=args.max)
        aas.put_scaling_policy(
            PolicyName="shopfast-invocations-target",
            ServiceNamespace="sagemaker",
            ResourceId=resource_id,
            ScalableDimension=dim,
            PolicyType="TargetTrackingScaling",
            TargetTrackingScalingPolicyConfiguration={
                "TargetValue": args.target,
                "PredefinedMetricSpecification": {"PredefinedMetricType": "SageMakerVariantInvocationsPerInstance"},
                "ScaleOutCooldown": 60,    # escalar hacia arriba rápido ante picos
                "ScaleInCooldown": 300,    # bajar con calma para no oscilar
            },
        )
        print(f"Auto-scaling activo en {resource_id}: {args.min}-{args.max} instancias, objetivo {args.target} inv/instancia/min")
        pol = aas.describe_scaling_policies(ServiceNamespace="sagemaker", ResourceId=resource_id)
        for p in pol["ScalingPolicies"]:
            print(json.dumps({"politica": p["PolicyName"], "alarmas": [a["AlarmName"] for a in p.get("Alarms", [])]},
                             indent=2, ensure_ascii=False))
    except ClientError as e:
        print("No se pudo configurar auto-scaling:", e.response["Error"]["Code"], "-", e.response["Error"]["Message"])
        print("Si es AccessDenied, el rol de AWS Academy no lo permite: incluya esta política como diseño en el informe.")


if __name__ == "__main__":
    main()

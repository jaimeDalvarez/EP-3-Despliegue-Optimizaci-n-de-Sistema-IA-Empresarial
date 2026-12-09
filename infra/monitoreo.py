"""
Observabilidad de ShopFast en Amazon CloudWatch: crea (o actualiza) un dashboard y las
alarmas del sistema. Es idempotente: se puede ejecutar en cada despliegue.

Dashboard "ShopFast-Operacion":
  * API (métricas propias, namespace ShopFast/API): solicitudes/min, latencia p50/p95/p99
    con la línea del requisito de 500 ms, tasa de error 5xx y disponibilidad (heartbeat).
  * Modelo (AWS/SageMaker): invocaciones, ModelLatency p95, errores 4XX/5XX, CPU y
    número de instancias del auto-scaling.
  * Servidor (AWS/EC2): CPU y fallas de status check de la EC2 shopfast-app.

Alarmas (umbrales alineados con el caso: crítico p95 > 1,5 s o error > 5 %; advertencia
p95 > 500 ms, que es el requisito del negocio):
  shopfast-api-latencia-p95-advertencia   p95 API > 500 ms durante 3 de 5 min
  shopfast-api-latencia-p95-critica       p95 API > 1.500 ms durante 3 de 5 min
  shopfast-api-tasa-error-critica         errores 5xx / solicitudes > 5 % durante 3 de 5 min
  shopfast-api-sin-heartbeat              sin latido de la API 3 min seguidos (caída)
  shopfast-endpoint-latencia-p95          ModelLatency p95 > 100 ms (rollback blue/green)
  shopfast-endpoint-errores-5xx           errores 5XX del endpoint > 0 (rollback blue/green)
  shopfast-ec2-status-check               la EC2 falla su status check

    python infra/monitoreo.py                         # crea dashboard y alarmas
    python infra/monitoreo.py --email equipo@x.cl     # además, notificación por correo (SNS)
"""
from __future__ import annotations

import argparse
import json

import boto3
from botocore.exceptions import ClientError

NS_API = "ShopFast/API"
DIM_API = [{"Name": "Servicio", "Value": "api"}]


def dims_endpoint(endpoint: str) -> list[dict]:
    return [{"Name": "EndpointName", "Value": endpoint}, {"Name": "VariantName", "Value": "AllTraffic"}]


def widget(titulo, metricas, x, y, w=8, h=6, stat="Sum", periodo=60, anotaciones=None, yaxis=None, region="us-east-1"):
    props = {"title": titulo, "metrics": metricas, "view": "timeSeries", "region": region,
             "stat": stat, "period": periodo}
    if anotaciones:
        props["annotations"] = {"horizontal": anotaciones}
    if yaxis:
        props["yAxis"] = yaxis
    return {"type": "metric", "x": x, "y": y, "width": w, "height": h, "properties": props}


def cuerpo_dashboard(endpoint: str, instancia: str | None, region: str) -> dict:
    ep = ["EndpointName", endpoint, "VariantName", "AllTraffic"]
    api = ["Servicio", "api"]
    w = [
        {"type": "text", "x": 0, "y": 0, "width": 24, "height": 2, "properties": {"markdown":
            "## ShopFast · Operación del sistema de recomendación\n"
            "Requisito de negocio: p95 bajo 500 ms y 99 % de disponibilidad en horario comercial. "
            "Alarmas: advertencia p95 > 500 ms · crítica p95 > 1,5 s o error > 5 %."}},
        widget("API · solicitudes por minuto", [[NS_API, "Solicitudes", *api, {"label": "Solicitudes"}],
                                               [NS_API, "Errores4xx", *api, {"label": "4xx"}],
                                               [NS_API, "Errores5xx", *api, {"label": "5xx", "color": "#d62728"}]],
               0, 2, region=region),
        widget("API · latencia (ms)", [[NS_API, "Latencia", *api, {"stat": "p50", "label": "p50"}],
                                      [NS_API, "Latencia", *api, {"stat": "p95", "label": "p95"}],
                                      [NS_API, "Latencia", *api, {"stat": "p99", "label": "p99"}]],
               8, 2, stat="p95", anotaciones=[{"label": "Requisito 500 ms", "value": 500, "color": "#d62728"}],
               region=region),
        widget("API · tasa de error 5xx (%) y disponibilidad", [
            [{"expression": "100*IF(s>0, e/s, 0)", "label": "Tasa de error 5xx (%)", "id": "tasa"}],
            [{"expression": "100*IF(h>0, 1, 0)", "label": "Disponibilidad (%)", "id": "disp", "yAxis": "right"}],
            [NS_API, "Errores5xx", *api, {"id": "e", "visible": False}],
            [NS_API, "Solicitudes", *api, {"id": "s", "visible": False}],
            [NS_API, "Heartbeat", *api, {"id": "h", "visible": False}]],
               16, 2, anotaciones=[{"label": "Crítico 5 %", "value": 5, "color": "#d62728"}],
               yaxis={"left": {"min": 0}, "right": {"min": 0, "max": 105}}, region=region),
        widget("Modelo · invocaciones del endpoint", [["AWS/SageMaker", "Invocations", *ep],
                                                     ["AWS/SageMaker", "Invocation5XXErrors", *ep],
                                                     ["AWS/SageMaker", "Invocation4XXErrors", *ep]], 0, 8, region=region),
        widget("Modelo · latencia (µs)", [["AWS/SageMaker", "ModelLatency", *ep, {"stat": "p95", "label": "ModelLatency p95"}],
                                         ["AWS/SageMaker", "OverheadLatency", *ep, {"stat": "p95", "label": "Overhead p95"}]],
               8, 8, stat="p95", region=region),
        widget("Modelo · CPU (%) e instancias", [
            ["/aws/sagemaker/Endpoints", "CPUUtilization", *ep, {"stat": "Average", "label": "CPU % (suma de vCPU)"}],
            ["/aws/sagemaker/Endpoints", "MemoryUtilization", *ep, {"stat": "Average", "label": "Memoria %"}],
            ["AWS/SageMaker", "InvocationsPerInstance", *ep, {"stat": "Sum", "label": "Inv./instancia", "yAxis": "right"}]],
               16, 8, stat="Average", region=region),
    ]
    if instancia:
        w.append(widget("EC2 shopfast-app · CPU (%) y status check", [
            ["AWS/EC2", "CPUUtilization", "InstanceId", instancia, {"stat": "Average", "label": "CPU %"}],
            ["AWS/EC2", "StatusCheckFailed", "InstanceId", instancia, {"stat": "Maximum", "label": "Status check fallido",
                                                                        "yAxis": "right"}]],
                        0, 14, w=12, stat="Average", periodo=300, region=region))
    w.append({"type": "alarm", "x": 12 if instancia else 0, "y": 14, "width": 12 if instancia else 24, "height": 6,
              "properties": {"title": "Estado de las alarmas", "alarms": []}})  # se completa en main()
    return {"widgets": w}


def alarmas(endpoint: str, instancia: str | None) -> list[dict]:
    base = dict(EvaluationPeriods=5, DatapointsToAlarm=3, Period=60)
    a = [
        dict(AlarmName="shopfast-api-latencia-p95-advertencia", Namespace=NS_API, MetricName="Latencia",
             Dimensions=DIM_API, ExtendedStatistic="p95", Threshold=500, ComparisonOperator="GreaterThanThreshold",
             TreatMissingData="notBreaching", AlarmDescription="Advertencia: p95 de la API sobre el requisito de 500 ms", **base),
        dict(AlarmName="shopfast-api-latencia-p95-critica", Namespace=NS_API, MetricName="Latencia",
             Dimensions=DIM_API, ExtendedStatistic="p95", Threshold=1500, ComparisonOperator="GreaterThanThreshold",
             TreatMissingData="notBreaching", AlarmDescription="Crítica: p95 de la API sobre 1,5 s", **base),
        dict(AlarmName="shopfast-api-tasa-error-critica", Threshold=5, ComparisonOperator="GreaterThanThreshold",
             EvaluationPeriods=5, DatapointsToAlarm=3, TreatMissingData="notBreaching",
             AlarmDescription="Crítica: más de 5 % de respuestas 5xx",
             Metrics=[
                 {"Id": "tasa", "Expression": "100*IF(s>0, e/s, 0)", "Label": "Tasa 5xx %", "ReturnData": True},
                 {"Id": "e", "ReturnData": False, "MetricStat": {"Metric": {"Namespace": NS_API, "MetricName": "Errores5xx",
                  "Dimensions": DIM_API}, "Period": 60, "Stat": "Sum"}},
                 {"Id": "s", "ReturnData": False, "MetricStat": {"Metric": {"Namespace": NS_API, "MetricName": "Solicitudes",
                  "Dimensions": DIM_API}, "Period": 60, "Stat": "Sum"}}]),
        dict(AlarmName="shopfast-api-sin-heartbeat", Namespace=NS_API, MetricName="Heartbeat", Dimensions=DIM_API,
             Statistic="Sum", Period=60, EvaluationPeriods=3, DatapointsToAlarm=3, Threshold=1,
             ComparisonOperator="LessThanThreshold", TreatMissingData="breaching",
             AlarmDescription="Crítica: la API no reporta latido (caída o EC2 detenida)"),
        dict(AlarmName="shopfast-endpoint-latencia-p95", Namespace="AWS/SageMaker", MetricName="ModelLatency",
             Dimensions=dims_endpoint(endpoint), ExtendedStatistic="p95", Threshold=100_000,  # µs = 100 ms
             ComparisonOperator="GreaterThanThreshold", TreatMissingData="notBreaching",
             AlarmDescription="Latencia del modelo p95 > 100 ms (dispara rollback blue/green)", **base),
        dict(AlarmName="shopfast-endpoint-errores-5xx", Namespace="AWS/SageMaker", MetricName="Invocation5XXErrors",
             Dimensions=dims_endpoint(endpoint), Statistic="Sum", Period=60, EvaluationPeriods=2, DatapointsToAlarm=2,
             Threshold=0, ComparisonOperator="GreaterThanThreshold", TreatMissingData="notBreaching",
             AlarmDescription="Errores 5XX del endpoint (dispara rollback blue/green)"),
    ]
    if instancia:
        a.append(dict(AlarmName="shopfast-ec2-status-check", Namespace="AWS/EC2", MetricName="StatusCheckFailed",
                      Dimensions=[{"Name": "InstanceId", "Value": instancia}], Statistic="Maximum", Period=60,
                      EvaluationPeriods=2, DatapointsToAlarm=2, Threshold=0, ComparisonOperator="GreaterThanThreshold",
                      TreatMissingData="breaching", AlarmDescription="La EC2 de la aplicación falla su status check"))
    return a


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", default="us-east-1")
    ap.add_argument("--endpoint-name", default="shopfast-endpoint")
    ap.add_argument("--dashboard", default="ShopFast-Operacion")
    ap.add_argument("--email", default=None, help="Suscribe este correo a las alarmas (SNS; hay que confirmar el correo)")
    args = ap.parse_args()

    s = boto3.Session(region_name=args.region)
    cw, ec2 = s.client("cloudwatch"), s.client("ec2")
    r = ec2.describe_instances(Filters=[{"Name": "tag:Name", "Values": ["shopfast-app"]},
                                        {"Name": "instance-state-name", "Values": ["running", "stopped"]}])
    inst = [i["InstanceId"] for x in r["Reservations"] for i in x["Instances"]]
    instancia = inst[0] if inst else None

    acciones = []
    if args.email:
        try:
            sns = s.client("sns")
            topic = sns.create_topic(Name="shopfast-alertas")["TopicArn"]
            sns.subscribe(TopicArn=topic, Protocol="email", Endpoint=args.email)
            acciones = [topic]
            print(f"SNS: {topic} (confirme la suscripción en {args.email})")
        except ClientError as e:
            print("SNS no disponible en esta cuenta:", e.response["Error"]["Code"])

    nombres = []
    for a in alarmas(args.endpoint_name, instancia):
        if acciones and "advertencia" not in a["AlarmName"]:
            a.update(AlarmActions=acciones, OKActions=acciones)
        cw.put_metric_alarm(**a)
        nombres.append(a["AlarmName"])
        print("Alarma:", a["AlarmName"])

    cuerpo = cuerpo_dashboard(args.endpoint_name, instancia, args.region)
    cuenta = s.client("sts").get_caller_identity()["Account"]
    cuerpo["widgets"][-1]["properties"]["alarms"] = [
        f"arn:aws:cloudwatch:{args.region}:{cuenta}:alarm:{n}" for n in nombres]
    cw.put_dashboard(DashboardName=args.dashboard, DashboardBody=json.dumps(cuerpo))
    print(f"\nDashboard: https://{args.region}.console.aws.amazon.com/cloudwatch/home?region={args.region}"
          f"#dashboards/dashboard/{args.dashboard}")


if __name__ == "__main__":
    main()

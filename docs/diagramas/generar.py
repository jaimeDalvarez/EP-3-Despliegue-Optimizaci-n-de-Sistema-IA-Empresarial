"""
Genera los diagramas de arquitectura (modelo C4 en sus 4 niveles, despliegue, flujos de
runtime y pipeline CI/CD) con Graphviz. Fuente versionada junto al código (docs-as-code).

    python docs/diagramas/generar.py      # requiere el comando `dot` (Graphviz)
"""
import subprocess
from pathlib import Path

D = Path(__file__).resolve().parent
FONT = "DejaVu Sans"

# Paleta C4 (Simon Brown)
PERSONA, SISTEMA, CONT, COMP, EXT, AWS = "#08427b", "#1168bd", "#438dd5", "#85bbf0", "#8a8a8a", "#d86613"

CAB = f'''  graph [fontname="{FONT}", fontsize=13, pad=0.3, nodesep=0.35, ranksep=0.5, labelloc=t, newrank=true];
  node  [fontname="{FONT}", fontsize=11, shape=box, style="rounded,filled", color="#ffffff", fontcolor="#ffffff", margin="0.18,0.10"];
  edge  [fontname="{FONT}", fontsize=9.5, color="#555555", fontcolor="#333333", arrowsize=0.8];
'''


def n(id_, titulo, tipo, desc, color, fc="#ffffff", forma="box", ancho=None):
    w = f', width={ancho}' if ancho else ""
    partes = [f"<b>{titulo}</b>"] + ([f'<font point-size="9">[{tipo}]</font>'] if tipo else []) \
        + ([f'<font point-size="9.5">{desc}</font>'] if desc else [])
    lab = "<" + "<br/>".join(partes) + ">"
    return f'  {id_} [label={lab}, fillcolor="{color}", fontcolor="{fc}", shape={forma}{w}];\n'


def render(nombre, cuerpo, titulo, rankdir="TB"):
    src = f'digraph G {{\n  label=<<b>{titulo}</b>>;\n  rankdir={rankdir};\n{CAB}{cuerpo}}}\n'
    (D / f"{nombre}.dot").write_text(src, encoding="utf-8")
    subprocess.run(["dot", "-Tpng", "-Gdpi=200", "-o", str(D / f"{nombre}.png"), str(D / f"{nombre}.dot")], check=True)
    print("ok", nombre)


# --------------------------------------------------------------------------- C4 · Nivel 1
render("c4_1_contexto", (
    n("cliente", "Cliente de ShopFast", "Persona", "Compra electrónica en la tienda online;<br/>recibe vitrinas personalizadas", PERSONA, forma="box")
    + n("negocio", "Equipo de negocio y marketing", "Persona", "Revisa recomendaciones explicadas,<br/>calidad del modelo y operación", PERSONA)
    + n("equipo", "Equipo de datos y plataforma", "Persona", "Entrena, despliega y opera<br/>(Equipo 3)", PERSONA)
    + n("sistema", "Sistema de recomendación ShopFast", "Sistema de software",
        "Predice afinidad y probabilidad de compra por cliente-producto<br/>y entrega un Top-N explicado con decisión de negocio", SISTEMA, ancho=4.6)
    + n("tienda", "Tienda online ShopFast", "Sistema externo", "Frontend React: «Recomendado para ti»<br/>y «También te puede interesar»", EXT)
    + n("aws", "Amazon Web Services", "Plataforma cloud / AIaaS", "SageMaker, EC2, S3, CloudWatch,<br/>Systems Manager, IAM", AWS)
    + n("github", "GitHub", "Sistema externo", "Repositorio y GitHub Actions (CI/CD)", EXT)
    + n("le", "Let's Encrypt", "Sistema externo", "Certificados TLS", EXT)
    + '''  cliente -> tienda [label="navega y compra (HTTPS)"];
  tienda -> sistema [label="pide Top-N y envía eventos\\nREST/JSON · HTTPS · X-API-Key"];
  negocio -> sistema [label="usa el dashboard (HTTPS)"];
  equipo -> github [label="push de código y modelo"];
  github -> sistema [label="despliega releases\\nversionadas"];
  sistema -> aws [label="inferencia, métricas, logs\\n(SigV4 · rol IAM)"];
  sistema -> le [label="emite/renueva certificado"];
  {rank=same; cliente; negocio; equipo}
  {rank=same; aws; le}
'''), "C4 · Nivel 1 — Diagrama de contexto")

# --------------------------------------------------------------------------- C4 · Nivel 2
render("c4_2_contenedores", (
    n("tienda", "Tienda online ShopFast", "Sistema externo · React", "Consume la API", EXT)
    + n("negocio", "Negocio y marketing", "Persona", "", PERSONA)
    + '''  subgraph cluster_sys { label=<<b>Sistema de recomendación ShopFast</b>>; style="dashed,rounded"; color="#1168bd"; fontcolor="#1168bd";
    subgraph cluster_ec2 { label="EC2 t3.medium · Docker Compose"; style="rounded"; color="#bbbbbb"; fontcolor="#666666";
'''
    + n("caddy", "Proxy inverso", "Caddy 2.8", "TLS 1.2/1.3, HSTS,<br/>cabeceras de seguridad", CONT)
    + n("api", "API de recomendaciones", "Python · FastAPI · Uvicorn ×2", "Auth, rate limit, features, ranking,<br/>explicación, OpenAPI, métricas", CONT, ancho=3.2)
    + n("dash", "Dashboard", "Python · Streamlit", "Top-N explicado, calidad del modelo,<br/>operación y simulador de eventos", CONT)
    + n("rabbit", "Broker de mensajes", "RabbitMQ 3.13", "Exchange topic «shopfast»,<br/>colas durables y DLQ", CONT)
    + n("worker", "Worker de eventos", "Python · pika", "Persiste eventos y auditoría<br/>con ack manual", CONT)
    + n("db", "Base de eventos", "SQLite (WAL) · volumen", "Interacciones nuevas y<br/>predicciones servidas", CONT, forma="cylinder")
    + '''    }
'''
    + n("ep", "Endpoint de inferencia", "SageMaker real-time · TF Serving 2.16", "MLP multietiqueta (SavedModel)<br/>ml.m5.large · auto-scaling 1-3", CONT, ancho=3.2)
    + n("nb", "Entrenamiento", "SageMaker notebook · TensorFlow 2.22", "Notebook: ETL, entrenamiento,<br/>evaluación y exportación", CONT)
    + n("s3", "Almacén de artefactos", "Amazon S3", "Dataset, model.tar.gz, releases<br/>de la app, artefactos de serving", CONT, forma="cylinder")
    + '''  }
'''
    + n("cw", "Amazon CloudWatch", "Observabilidad", "Métricas ShopFast/API y SageMaker,<br/>logs, dashboard y alarmas", AWS)
    + n("gha", "GitHub Actions", "CI/CD", "ci-cd.yml y modelo.yml", EXT)
    + '''  tienda -> caddy [label="HTTPS :443\\nREST/JSON"];
  negocio -> caddy [label="HTTPS"];
  caddy -> api [label="HTTP interno :8000"];
  caddy -> dash [label=":8501"];
  dash -> api [label="REST + X-API-Key"];
  api -> ep [label="invoke_endpoint\\nHTTPS + SigV4 (síncrono)"];
  api -> rabbit [label="AMQP publish\\n(asíncrono)"];
  rabbit -> worker [label="consume"];
  worker -> db [label="INSERT + ack"];
  api -> db [label="lee estadísticas", style=dashed];
  nb -> s3 [label="SavedModel + artefactos"];
  s3 -> ep [label="model.tar.gz"];
  api -> cw [label="PutMetricData", style=dashed];
  ep -> cw [label="métricas y logs", style=dashed];
  gha -> s3 [label="release <sha>.zip"];
  gha -> api [label="despliegue vía SSM", style=dashed];
  gha -> ep [label="blue/green", style=dashed];
'''), "C4 · Nivel 2 — Diagrama de contenedores")

# --------------------------------------------------------------------------- C4 · Nivel 3
render("c4_3_componentes", (
    n("cliente", "Tienda / Dashboard / Postman", "Cliente de la API", "", EXT)
    + '''  subgraph cluster_api { label=<<b>Contenedor: API de recomendaciones (FastAPI)</b>>; style="dashed,rounded"; color="#438dd5"; fontcolor="#438dd5";
'''
    + n("mw", "Middleware de medición", "FastAPI middleware", "X-Request-ID, tiempo de respuesta,<br/>log JSON estructurado", COMP, "#000000")
    + n("auth", "Autenticación", "APIKeyHeader", "Valida X-API-Key<br/>(401 si falta)", COMP, "#000000")
    + n("rl", "RateLimiter", "Token bucket en memoria", "100 req/min por clave<br/>(429 + Retry-After)", COMP, "#000000")
    + n("rutas", "Controladores REST", "Rutas /v1 + Pydantic", "recomendaciones, predicciones,<br/>eventos, modelo, estadísticas, health", COMP, "#000000", ancho=3.0)
    + n("reco", "Recomendador", "shopfast.recommender", "Candidatos, filtros, ranking,<br/>decisión de negocio y motivos", COMP, "#000000", ancho=3.0)
    + n("cache", "TTLCache", "Caché en memoria", "Top-N por 5 min<br/>(66 % de aciertos en AWS)", COMP, "#000000")
    + n("feat", "Features y Preprocesador", "shopfast.features", "Perfiles cliente/producto, temporales,<br/>IQR + RobustScaler (mismo código que entrenamiento)", COMP, "#000000", ancho=3.4)
    + n("pred", "Predictor (estrategia)", "SageMaker · TFServing · Local", "Invoca el modelo en lotes<br/>de 1.000 filas", COMP, "#000000")
    + n("pub", "Publicador de eventos", "RabbitPublisher / NullPublisher", "evento.interaccion<br/>prediccion.servida", COMP, "#000000")
    + n("met", "Métricas", "MetricasAPI + MetricasCloudWatch", "p50/p95/p99 y errores locales;<br/>Heartbeat, Latencia, 5xx a CloudWatch", COMP, "#000000")
    + n("art", "Artefactos de serving", "CSV + JSON (volumen ro)", "Catálogo, perfiles, preprocesador,<br/>umbrales y métricas", COMP, "#000000", forma="cylinder")
    + '''  }
'''
    + n("ep", "Endpoint SageMaker", "Contenedor externo", "TF Serving", CONT)
    + n("rabbit", "RabbitMQ", "Contenedor externo", "", CONT)
    + n("cw", "CloudWatch", "AWS", "", AWS)
    + '''  cliente -> mw [label="HTTP"];
  mw -> auth; auth -> rl; rl -> rutas [label="solicitud permitida"];
  rutas -> reco [label="recomendar() /\\npuntuar_pares()"];
  reco -> cache [label="get/set"];
  reco -> feat [label="features de\\n2.500 candidatos"];
  reco -> pred [label="predict(X[n×21])"];
  feat -> art [label="carga al iniciar"];
  pred -> ep [label="HTTPS + SigV4"];
  rutas -> pub [label="tarea en 2.º plano"];
  pub -> rabbit [label="AMQP"];
  mw -> met [label="registrar()"];
  met -> cw [label="cada 60 s"];
'''), "C4 · Nivel 3 — Componentes de la API")

# --------------------------------------------------------------------------- C4 · Nivel 4
CLS = 'shape=plain, style="", fontcolor="#000000"'


def clase(id_, nombre, atributos, metodos, estereotipo=""):
    est = f'<tr><td><font point-size="9">«{estereotipo}»</font></td></tr>' if estereotipo else ""
    at = "<br align='left'/>".join(atributos) + "<br align='left'/>" if atributos else " "
    me = "<br align='left'/>".join(metodos) + "<br align='left'/>"
    return (f'  {id_} [{CLS}, label=<<table border="1" cellborder="0" cellspacing="0" cellpadding="5" bgcolor="#eef5fc" color="#438dd5">'
            f'{est}<tr><td bgcolor="#85bbf0"><b>{nombre}</b></td></tr>'
            f'<tr><td align="left" balign="left" sides="t">{at}</td></tr>'
            f'<tr><td align="left" balign="left" sides="t">{me}</td></tr></table>>];\n')


render("c4_4_codigo", (
    clase("reco", "Recomendador", ["+ PESO_AFINIDAD = 0.6", "+ PESO_CONVERSION = 0.4", "+ umbrales: dict", "+ catalogo: DataFrame"],
          ["+ recomendar(user_id, top_n, hora, dia, categoria,", "      precio_max, orden, max_por_categoria) → dict",
           "+ puntuar_pares(items, hora, dia) → list", "+ usuario_conocido(id) / producto_existe(id)",
           "- _features(pares) → DataFrame", "- _decision(p_afinidad, p_compra) → str", "- _explicar(fila, categoria) → list[str]"])
    + clase("app", "api.main (FastAPI)", ["+ estado: Estado", "+ settings: Settings", "+ limiter: RateLimiter"],
            ["+ inicializar(settings, reco, publisher)", "+ autenticar(request, api_key)", "+ medir(request) «middleware»",
             "+ recomendaciones() / predicciones() / eventos()"], "módulo")
    + clase("proto", "Predictor", ["+ nombre: str"], ["+ predict(X: ndarray[n×21]) → ndarray[n×2]"], "Protocol")
    + clase("sm", "SageMakerPredictor", ["- runtime: boto3 sagemaker-runtime", "- batch_size = 1000"], ["+ predict(X)"])
    + clase("tfs", "TFServingPredictor", ["- url: str", "- sesión HTTP"], ["+ predict(X)"])
    + clase("loc", "LocalPredictor", ["- modelo: SavedModel"], ["+ predict(X)"])
    + clase("cache", "TTLCache", ["- maxsize = 2048", "- ttl_s = 300", "+ hits / misses"], ["+ get(clave)", "+ set(clave, valor)"])
    + clase("prep", "Preprocesador", ["- límites IQR", "- RobustScaler", "- categorías one-hot"],
            ["+ fit(df) → Preprocesador", "+ transform(df) → ndarray", "+ to_dict() / from_dict()", "+ feature_names"])
    + clase("pub", "RabbitPublisher", ["- exchange «shopfast» (topic)"], ["+ publicar(routing_key, payload) → bool", "+ disponible() → bool"])
    + clase("cw", "MetricasCloudWatch", ["- namespace ShopFast/API", "- intervalo = 60 s"], ["+ registrar(estado, ms)", "+ construir_datos() → list", "+ publicar() / iniciar()"])
    + '''  edge [fontsize=9];
  proto -> sm [dir=back, arrowtail=empty, style=dashed, label="implementa"];
  proto -> tfs [dir=back, arrowtail=empty, style=dashed];
  proto -> loc [dir=back, arrowtail=empty, style=dashed];
  reco -> proto [arrowhead=vee, label="usa (inyección)"];
  reco -> cache [dir=back, arrowtail=diamond, label="compone"];
  reco -> prep [arrowhead=vee, label="usa"];
  app -> reco [arrowhead=vee, label="crea e invoca"];
  app -> pub [arrowhead=vee, label="publica eventos"];
  app -> cw [arrowhead=vee, label="registra métricas"];
  {rank=same; reco; pub; cw}
  {rank=same; cache; prep; proto}
  {rank=same; sm; tfs; loc}
'''), "C4 · Nivel 4 — Código del núcleo de recomendación (diagrama de clases)")

# --------------------------------------------------------------------------- Despliegue AWS
render("despliegue_aws", (
    '''  subgraph cluster_aws { label=<<b>AWS · us-east-1 (cuenta AWS Academy, rol LabRole)</b>>; style="rounded"; color="#d86613"; fontcolor="#d86613";
    subgraph cluster_vpc { label="VPC por defecto · security group shopfast-app-sg (entrada 22, 80, 443)"; style="dashed,rounded"; color="#999999"; fontcolor="#666666";
      subgraph cluster_ec2 { label="EC2 t3.medium · Amazon Linux 2023 · LabInstanceProfile · IMDSv2"; style="rounded"; color="#438dd5"; fontcolor="#438dd5";
'''
    + n("caddy", "caddy", "contenedor", ":80 → :443 (público)", CONT)
    + n("api", "api", "contenedor ×2 procesos", "127.0.0.1:8000", CONT)
    + n("dash", "dashboard", "contenedor", "127.0.0.1:8501", CONT)
    + n("rabbit", "rabbitmq", "contenedor", "127.0.0.1:15672 (túnel SSH)", CONT)
    + n("worker", "worker", "contenedor", "volumen eventos", CONT)
    + '''      }
    }
    subgraph cluster_sm { label="SageMaker AI"; style="rounded"; color="#438dd5"; fontcolor="#438dd5";
'''
    + n("ep", "shopfast-endpoint", "real-time · variante AllTraffic", "ml.m5.large · 1-3 instancias<br/>target 70 inv/instancia/min", CONT)
    + n("nb", "Notebook instance", "ml.t3.medium", "Entrenamiento y pruebas de carga", CONT)
    + '''    }
'''
    + n("s3", "S3 sagemaker-us-east-1-&lt;cuenta&gt;", "bucket", "shopfast/model/&lt;fecha&gt;/ · shopfast/app/releases/&lt;sha&gt;.zip<br/>current · previous · env (SSE-AES256)", AWS, forma="cylinder")
    + n("cw", "CloudWatch", "servicio", "Dashboard ShopFast-Operacion<br/>7 alarmas · logs del endpoint", AWS)
    + n("ssm", "Systems Manager", "Run Command", "Despliegue sin SSH", AWS)
    + n("aas", "Application Auto Scaling", "servicio", "Target tracking", AWS)
    + '''  }
'''
    + n("internet", "Internet", "Clientes, tienda, Postman", "api.&lt;ip&gt;.sslip.io · dashboard.&lt;ip&gt;.sslip.io", EXT)
    + n("gha", "GitHub Actions", "runner ubuntu-latest", "credenciales temporales en Secrets", EXT)
    + '''  internet -> caddy [label="HTTPS 443"];
  caddy -> api; caddy -> dash; dash -> api; api -> rabbit; rabbit -> worker;
  api -> ep [label="HTTPS + SigV4"];
  aas -> ep [label="ajusta instancias"];
  ep -> cw [style=dashed]; api -> cw [style=dashed, label="ShopFast/API"];
  nb -> s3; s3 -> ep [label="model.tar.gz"];
  gha -> s3 [label="release"]; gha -> ssm [label="send_command"]; ssm -> caddy [label="docker compose up", lhead=cluster_ec2, style=dashed];
  gha -> ep [label="update_endpoint\\nblue/green", style=dashed];
'''), "Vista de despliegue en AWS", rankdir="TB")

# --------------------------------------------------------------------------- Flujos de runtime
render("flujo_entrenamiento", (
    n("csv", "Dataset", "S3 / data/", "150.000 interacciones<br/>12 meses", CONT, forma="cylinder")
    + n("etl", "1 · Limpieza y etiquetas", "pandas", "is_high_rating (rating ≥ 4)<br/>is_conversion (carro o compra)", COMP, "#000000")
    + n("split", "2 · Split estratificado", "scikit-learn", "64 % train · 16 % val · 20 % test", COMP, "#000000")
    + n("fe", "3 · Features sin fuga", "shopfast.features", "Perfiles fuera de pliegue (5-fold)<br/>+ IQR + RobustScaler", COMP, "#000000")
    + n("tr", "4 · Entrenamiento", "TensorFlow 2.22", "MLP 64-32-16 · EarlyStopping<br/>~72 s en ml.t3.medium (CPU)", COMP, "#000000")
    + n("ev", "5 · Evaluación", "test no visto", "AUC, lift@10 %, umbral<br/>calibrado en validación", COMP, "#000000")
    + n("gate", "6 · Puerta de calidad", "validar_modelo.py", "AUC ≥ 0,62 · lift ≥ 2,0<br/>recall ≥ 0,40", COMP, "#000000")
    + n("exp", "7 · Exportación", "SavedModel 1/ + artefactos", "metrics.json, perfiles,<br/>preprocesador, catálogo", COMP, "#000000")
    + n("dep", "8 · Despliegue", "modelo.yml · deploy.py", "Blue/green en SageMaker<br/>con rollback por alarma", CONT)
    + '''  {rank=same; csv; etl; split}
  {rank=same; tr; fe}
  {rank=same; ev; gate}
  {rank=same; exp; dep}
  csv -> etl -> split; split -> fe; tr -> fe [dir=back]; tr -> ev; ev -> gate;
  gate -> exp [label="aprobado"];
  gate -> tr [label="rechazado:\\najustar", style=dashed, constraint=false];
  exp -> dep [label="git push\\nartifacts/"];
'''), "Flujo de entrenamiento y despliegue del modelo (semanal)", rankdir="TB")

render("flujo_prediccion", (
    n("c", "Tienda", "cliente", "GET /v1/recomendaciones/USR_04235", EXT)
    + n("k", "Caddy", "TLS", "", CONT)
    + n("a", "API", "FastAPI", "", CONT)
    + n("ca", "TTLCache", "", "", COMP, "#000000")
    + n("f", "Features", "", "2.500 candidatos × 21", COMP, "#000000")
    + n("e", "Endpoint SageMaker", "TF Serving", "3-8 ms (CloudWatch)", CONT)
    + n("r", "Ranking y explicación", "", "relevancia = 0,6·afin + 0,4·compra<br/>decisión + motivos", COMP, "#000000")
    + n("q", "RabbitMQ → worker", "asíncrono", "prediccion.servida", CONT)
    + '''  c -> k [label="1 · HTTPS + X-API-Key"];
  k -> a [label="2 · proxy"];
  a -> a [label="3 · auth + rate limit"];
  a -> ca [label="4 · ¿en caché?"];
  ca -> c [label="4a · sí: 200\\n(cache=true)", style=dashed, constraint=false];
  a -> f [label="5 · no: armar\\nfeatures"];
  f -> e [label="6 · invoke_endpoint\\n(lote)"];
  e -> r [label="7 · [P(afinidad), P(compra)]\\n× 2.500"];
  r -> c [label="8 · 200 Top-10 explicado\\n(p95 260 ms con 20 usuarios)", constraint=false];
  r -> q [label="9 · auditoría\\n(no bloquea)", style=dashed];
  {rank=same; c; k; a}
  {rank=same; ca; f; e}
  {rank=same; r; q}
'''), "Flujo de predicción: Top-N en línea (síncrono)", rankdir="TB")

render("flujo_eventos", (
    n("c", "Tienda", "cliente", "POST /v1/eventos {purchase}", EXT)
    + n("a", "API", "FastAPI", "valida con Pydantic", CONT)
    + n("x", "Exchange «shopfast»", "RabbitMQ topic", "mensaje persistente,<br/>publisher confirms", CONT)
    + n("qi", "q.interacciones", "cola durable", "evento.interaccion", CONT)
    + n("qp", "q.predicciones", "cola durable", "prediccion.servida", CONT)
    + n("dl", "q.dead", "DLQ", "mensajes inválidos", "#d62728")
    + n("w", "Worker", "pika · ack manual", "", CONT)
    + n("db", "SQLite", "eventos · predicciones", "insumo del reentrenamiento", CONT, forma="cylinder")
    + '''  c -> a [label="1 · HTTPS"];
  a -> c [label="2 · 202 Accepted\\n(no espera al worker)", style=dashed, constraint=false];
  a -> x [label="3 · publish"];
  x -> qi [label="evento.#"]; x -> qp [label="prediccion.#"];
  qi -> w; qp -> w;
  w -> db [label="4 · INSERT + ack"];
  w -> dl [label="nack sin\\nreencolar", style=dashed];
  {rank=same; c; a; x}
  {rank=same; qi; qp}
  {rank=same; w; dl; db}
'''), "Flujo de consumo de eventos: ingesta asíncrona (Pub/Sub)", rankdir="TB")

# --------------------------------------------------------------------------- Pipeline CI/CD
render("pipeline_cicd", (
    n("dev", "git push a main", "desarrollador", "o pull request", EXT)
    + '''  subgraph cluster_app { label=<<b>ci-cd.yml · aplicación</b>>; style="rounded"; color="#438dd5"; fontcolor="#438dd5";
'''
    + n("c1", "1 · Calidad (build y test)", "job calidad", "ruff · bandit · pip-audit<br/>36 pruebas pytest (cobertura 80 %)<br/>puerta de calidad del modelo", CONT)
    + n("c2", "2 · Imágenes", "job imagenes", "docker compose build ×3<br/>Trivy (CRITICAL)<br/>prueba funcional E2E 10/10", CONT)
    + n("ap", "Aprobación manual", "environment produccion", "revisor requerido", "#f2c037", "#000000", forma="diamond")
    + n("c3", "3 · Despliegue", "job desplegar", "release &lt;sha&gt;.zip → S3 → SSM<br/>health check de versión<br/>smoke HTTPS público", CONT)
    + n("rb", "Rollback automático", "a la release previous", "", "#d62728")
    + '''  }
  subgraph cluster_mod { label=<<b>modelo.yml · modelo</b>>; style="rounded"; color="#2ca02c"; fontcolor="#2ca02c";
'''
    + n("m1", "1 · Validar", "job validar", "AUC, lift, recall mínimos<br/>pruebas de features", CONT)
    + n("m2", "2 · Blue/green SageMaker", "job desplegar-modelo", "flota nueva al 100 %<br/>horneado 5 min · alarmas", CONT)
    + n("mr", "Rollback de SageMaker", "a la flota blue", "", "#d62728")
    + '''  }
  dev -> c1 -> c2 -> ap -> c3;
  c3 -> rb [label="falla health/smoke", style=dashed];
  dev -> m1 [label="cambia artifacts/model/**"];
  m1 -> m2 [label="aprobado + revisor"];
  m2 -> mr [label="alarma latencia p95\\no errores 5XX", style=dashed];
'''), "Pipeline CI/CD implementado (GitHub Actions)", rankdir="TB")

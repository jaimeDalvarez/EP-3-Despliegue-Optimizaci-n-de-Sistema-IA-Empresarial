# ShopFast · Sistema de recomendación con IA en AWS (EFT, versión final)

[![ci-cd](https://github.com/jaimeDalvarez/EP-3-Despliegue-Optimizaci-n-de-Sistema-IA-Empresarial/actions/workflows/ci-cd.yml/badge.svg)](https://github.com/jaimeDalvarez/EP-3-Despliegue-Optimizaci-n-de-Sistema-IA-Empresarial/actions/workflows/ci-cd.yml)

**ITY1102 Arquitectura de Sistemas de Inteligencia Artificial · Duoc UC · Equipo 3**

Sistema de recomendación de productos para ShopFast, una tienda online de electrónica. Una red neuronal multietiqueta en TensorFlow estima, para cada par cliente–producto:

* **P(alta afinidad)**: probabilidad de que el cliente valore el producto con 4 o más.
* **P(conversión)**: probabilidad de que lo agregue al carro o lo compre.

Con esas dos probabilidades arma el **Top-10 por cliente** y explica cada recomendación en lenguaje de negocio.

```mermaid
flowchart LR
    U[Tienda / Postman] -- HTTPS + X-API-Key --> C[Caddy<br/>TLS Let's Encrypt]
    D[Dashboard<br/>Streamlit] -- REST --> A
    C --> A[API REST<br/>FastAPI]
    C --> D
    A -- invoke_endpoint<br/>HTTPS + IAM --> S[(Endpoint SageMaker<br/>TF Serving · ml.m5.large<br/>auto-scaling 1-3)]
    A -- AMQP publish --> R[[RabbitMQ<br/>exchange topic]]
    R --> W[Worker]
    W --> DB[(SQLite<br/>eventos y auditoría)]
    A -. lee estadísticas .-> DB
    S -. métricas y logs .-> CW[CloudWatch]
    subgraph EC2["EC2 t3.medium - Docker Compose"]
      C; A; D; R; W; DB
    end
```

## Novedades de la EFT

| Requisito de la pauta | Dónde está |
|---|---|
| Pipeline CI/CD (build, test, deploy) | `.github/workflows/ci-cd.yml` (app) y `modelo.yml` (modelo, blue/green) |
| Testing unitario, de integración y funcional | `tests/` (37 pruebas, 80 % de cobertura) y `e2e/prueba_funcional.py` (10 casos con el sistema real) |
| Monitoreo (uso y disponibilidad) | `shopfast/observabilidad.py` (métricas `ShopFast/API`) e `infra/monitoreo.py` (dashboard y 7 alarmas) |
| Seguridad | HTTPS, API Key, rate limit, IAM; bandit, pip-audit y Trivy en el pipeline |
| Diagramas C4 (4 niveles), despliegue y flujos | `docs/diagramas/` |
| Confiabilidad | Fallback a populares si el modelo cae; rollback automático en app y modelo |
| Evidencias de la ejecución en AWS (EFT) | `docs/evidencias/aws_eft/` (CI, CD con rollback, blue/green bajo carga, CloudWatch, capturas) |
| Guía de despliegue | `docs/GUIA_DESPLIEGUE.md` (incluye la configuración de GitHub para el CI/CD) |
| Informe técnico final (arc42) | `docs/entrega/EFT_Equipo3_Fuentes_Alvarez.pdf` y `.docx` |

```bash
pip install -r requirements-dev.txt
ruff check . && pytest -v                                   # 37 pruebas
PREDICTOR=tfserving docker compose --profile local up -d --build
BASE_URL=http://localhost:8000 SHOPFAST_API_KEY=<clave> PROBAR_FALLBACK=1 python e2e/prueba_funcional.py
```

## Resultados

| Métrica (test, 30.000 interacciones no vistas) | is_high_rating | is_conversion |
|---|---|---|
| AUC | 0,658 | 0,552 |
| Precision / Recall / F1 (umbral ajustado) | 0,374 / 0,461 / 0,413 | 0,303 / 0,454 / 0,363 |
| Accuracy (umbral ajustado) | 0,693 | 0,571 |
| Lift en el 10 % mejor puntuado | **2,35×** | 1,36× |
| AUC de un Gradient Boosting con las mismas variables | 0,661 | 0,556 |

* El modelo **llega al techo de señal del dataset**: un Gradient Boosting entrenado con las mismas variables obtiene el mismo AUC.
* Con el umbral de 0,5 anterior, el recall de conversión era **0 %**. El umbral calibrado en validación lo sube a 45 %.

### Rendimiento en AWS (1 de diciembre de 2026, evidencias en `docs/evidencias/`)

| Prueba | Solicitudes | Throughput | p50 | p95 | p99 | Errores |
|---|---|---|---|---|---|---|
| Endpoint SageMaker, invocación directa (100 llamadas) | 100 | — | 10,4 ms | 14,3 ms | 16,5 ms | 0 % |
| ModelLatency en CloudWatch (durante la carga) | 12.166 | 21 inv/s | 3,2 ms | 7,7 ms | 10,9 ms | 0 % |
| API, 50 usuarios, 5 min, 1 proceso Uvicorn | 9.552 | 32,0 req/s | 83 ms | 1.400 ms | 3.100 ms | 0,04 % |
| API, 50 usuarios, 5 min, **2 procesos** (optimización aplicada) | 10.564 | 35,3 req/s | **43 ms** | **710 ms** | **1.800 ms** | **0 %** |
| API, 20 usuarios, 2 min, 2 procesos | 1.800 | 15,1 req/s | 20 ms | **260 ms** ✅ | 520 ms | 0 % |

* El **modelo no es el cuello de botella**: responde en 3–8 ms y usa menos del 8 % de CPU. El tiempo se va en la API (features de 2.500 candidatos en Python, en una t3.medium).
* Con 20 usuarios simultáneos se cumple el requisito de **p95 < 500 ms**. Con 50 no, y la siguiente optimización está en `docs/ARQUITECTURA.md` (generación de candidatos).
* El **auto-scaling** se activó solo durante la prueba: el endpoint pasó de 1 a 3 instancias a las 08:02 UTC.
* Pruebas automáticas: **27 aprobadas** (`docs/evidencias/pytest.txt`).

## Qué se corrigió respecto de la versión anterior

| Problema | Efecto | Corrección |
|---|---|---|
| Las tasas por usuario/producto se calculaban con las mismas filas de entrenamiento (fuga de la etiqueta) | Validación AUC 0,72 vs test 0,57; el modelo aprendía algo que no existe en producción | Codificación **out-of-fold** (5 pliegues) en `shopfast/features.py` |
| Se desplegaba un `.keras`; TensorFlow Serving exige `1/saved_model.pb` | El endpoint quedaba en *Creating* con `no SavedModel bundles found!` | `model.export()` a `artifacts/model/1/` y `sagemaker/deploy.py` lo empaqueta bien |
| `inference.py` con `model_fn/predict_fn` y nombre de archivo distinto | El contenedor de TF Serving ignora esas funciones | El preprocesamiento vive en la API (mismo código que el entrenamiento); se elimina `inference.py` |
| Umbral fijo de 0,5 con clases desbalanceadas | Recall de conversión 0–6 % | Umbral por etiqueta calibrado en validación |
| Preprocesador en `joblib` (atado a la versión de scikit-learn) | Riesgo de error al cargar en otra versión | Preprocesador portable en JSON (numpy puro) |

## Estructura

```
├── modelo_IA_ShopFast.ipynb    Entrenamiento, evaluación, exportación y despliegue (ejecutar en SageMaker Studio)
├── data/                       Dataset (150.000 interacciones)
├── shopfast/                   Paquete compartido: features, recomendador, mensajería
├── artifacts/
│   ├── model/1/                SavedModel que sirve SageMaker (TensorFlow Serving)
│   └── serving/                Perfiles, catálogo, preprocesador, umbrales y métricas (CSV/JSON)
├── sagemaker/                  deploy · smoke_test · autoscaling · cloudwatch_report · cleanup
├── api/                        API REST FastAPI + Dockerfile
├── worker/                     Consumidor RabbitMQ + Dockerfile
├── dashboard/                  Dashboard Streamlit + Dockerfile
├── tests/                      23 casos de prueba (unitarias e integración)
├── load_tests/                 Locust + resumen de percentiles
├── infra/                      Caddyfile (HTTPS) y preparación de la EC2
├── docs/                       Guía de despliegue, arquitectura, casos de prueba, colección Postman
└── docker-compose.yml
```

## Inicio rápido

**1. Entrenar y desplegar el modelo (SageMaker Studio)**

Abrir `modelo_IA_ShopFast.ipynb` y ejecutar todas las celdas. La sección 12 crea el endpoint `shopfast-endpoint`, lo prueba, activa el auto-scaling y descarga las métricas de CloudWatch.

**2. Levantar la aplicación (EC2 con Docker)**

```bash
git clone <este-repo> shopfast && cd shopfast
cp .env.example .env        # completar claves y DOMINIO
docker compose up -d --build
```

* API y Swagger: `https://api.<IP-con-guiones>.sslip.io/docs`
* Dashboard: `https://dashboard.<IP-con-guiones>.sslip.io`

Paso a paso completo para AWS Academy: [`docs/GUIA_DESPLIEGUE.md`](docs/GUIA_DESPLIEGUE.md).

**Sin AWS** (desarrollo o plan B de la demo): `PREDICTOR=tfserving` en `.env` y `docker compose --profile local up -d --build`. Levanta el mismo servidor de modelos que usa SageMaker, pero en la máquina local.

## API REST

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/health` | Estado (sin autenticación) |
| GET | `/v1/recomendaciones/{user_id}` | Top-N con filtros (`top_n`, `categoria`, `precio_max`, `orden`, `max_por_categoria`) |
| POST | `/v1/predicciones` | Puntúa hasta 500 pares cliente–producto |
| POST | `/v1/eventos` | Registra una interacción → RabbitMQ (202 Accepted) |
| GET | `/v1/modelo` | Métricas, umbrales e importancia de variables |
| GET | `/v1/estadisticas` | Latencias p50/p95/p99, errores, caché y eventos procesados |
| GET | `/v1/usuarios/ejemplo` | Clientes con más historial (para la demo) |

Autenticación por encabezado `X-API-Key`. Límite de 100 solicitudes/min por clave (HTTP 429). Documentación OpenAPI en `/docs`.

```bash
curl -H "X-API-Key: $KEY" "https://api.<dominio>/v1/recomendaciones/USR_04235?top_n=5"
```

## Pruebas

```bash
pip install -r requirements-dev.txt
pytest -v                                   # 23 casos (27 ejecuciones con parámetros)
locust -f load_tests/locustfile.py --host https://api.<dominio> --headless -u 50 -r 5 -t 5m \
       --csv docs/evidencias/locust --html docs/evidencias/locust.html
python load_tests/resumen.py docs/evidencias/locust_stats.csv
```

Detalle de cada caso: [`docs/CASOS_DE_PRUEBA.md`](docs/CASOS_DE_PRUEBA.md).

## Tecnologías

TensorFlow/Keras · AWS SageMaker (TensorFlow Serving) · Application Auto Scaling · CloudWatch · S3 · EC2 · FastAPI · Streamlit · RabbitMQ · Docker Compose · Caddy · pytest · Locust

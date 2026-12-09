# Casos de prueba

Ejecución: `pytest -v` (31 casos, 37 ejecuciones con parámetros; cobertura 80 % de `shopfast` y `api`). Evidencia EFT: `docs/evidencias/pytest_eft.txt`. Las pruebas usan artefactos construidos desde una muestra del dataset real y un predictor falso determinista, así corren en segundos y sin AWS. Las pruebas contra el endpoint real son las de carga (CP-24 a CP-26) y `sagemaker/smoke_test.py`.

| ID | Tipo | Qué verifica | Entrada | Resultado esperado | Estado |
|---|---|---|---|---|---|
| CP-01 | Unitaria | Etiquetas de negocio | ratings 3,9/4,0/5,0; tipos view/click/purchase/add_to_cart | `is_high_rating` = 0,1,1,0; `is_conversion` = 0,0,1,1 | ✅ |
| CP-02 | Unitaria | Variables temporales | timestamps de sábado 21:15 y lunes 08:00 | hora 21/8, día 5/0, fin de semana 1/0 | ✅ |
| CP-03 | Unitaria | **Sin fuga de datos** (OOF) | Se invierte solo la etiqueta de la fila 0 | Su `u_tasa_high` OOF no cambia; la versión con fuga sí cambia | ✅ |
| CP-04 | Unitaria | Cold start en features | Usuario y producto inexistentes | Sin nulos; valores = promedios globales | ✅ |
| CP-05 | Unitaria | Preprocesador portable | Exportar a JSON y recargar | Transformación idéntica (sin training/serving skew) | ✅ |
| CP-06 | Unitaria | Robustez de entrada | Categoría desconocida, precio 10⁹ | One-hot en cero; precio recortado al límite IQR | ✅ |
| CP-07 | Unitaria | Top-N ordenado | `top_n=10` | 10 ítems, relevancia descendente, posiciones 1..10 | ✅ |
| CP-08 | Unitaria | Filtros de negocio | Categoría Gaming, precio ≤ 300, máx. 2 por categoría | Todos los ítems cumplen los filtros | ✅ |
| CP-09 | Unitaria | **Interpretabilidad** | Top-5 | Probabilidades en [0,1], decisión válida y ≥ 1 motivo | ✅ |
| CP-10 | Unitaria | **Optimización (caché)** | Misma solicitud dos veces | El modelo se invoca 1 vez; la 2.ª respuesta viene de caché | ✅ |
| CP-11 | Unitaria | Cold start en recomendación | `USR_999999` | `usuario_conocido=false` y 5 recomendaciones | ✅ |
| CP-12 | Integración | Salud del servicio | `GET /health` sin clave | 200, modelo activo, cabeceras `X-Request-ID` y `X-Response-Time-ms` | ✅ |
| CP-13 | Integración · Seguridad | Autenticación | Sin clave / clave falsa | 401 | ✅ |
| CP-14 | Integración | Contrato de la API | `GET /v1/recomendaciones/{id}?top_n=5` | 200 con los 10 campos documentados en OpenAPI | ✅ |
| CP-15 | Integración | Validación de entrada | `top_n=0`, `top_n=51`, `hora_dia=24`, ID mal formado | 422 (no llega al modelo) | ✅ |
| CP-16 | Integración · Seguridad | **Rate limiting** | 5 solicitudes con límite 3/min | 200,200,200 y luego 429 con `Retry-After` | ✅ |
| CP-17 | Integración | Predicción por lote | 3 pares en `POST /v1/predicciones` | 200; resultados en el mismo orden y con decisión por umbral | ✅ |
| CP-18 | Integración | Recurso inexistente | `PROD_99999` | 404 | ✅ |
| CP-19 | Integración · **Interoperabilidad** | Publicación en RabbitMQ | `POST /v1/eventos` (purchase) | 202 y mensaje `evento.interaccion` publicado | ✅ |
| CP-20 | Integración | Validación de eventos | `interaction_type="like"` | 422 | ✅ |
| CP-21 | Integración | Auditoría asíncrona | Una recomendación servida | Mensaje `prediccion.servida` publicado | ✅ |
| CP-22 | Integración · **Resiliencia** | Endpoint caído | El predictor lanza excepción | 200 con Top-N de populares (`modelo=fallback:mas-populares`), respeta filtros; con el fallback apagado, 503 controlado | ✅ |
| CP-23 | Integración | Documentación | `GET /openapi.json` y `/docs` | Rutas y esquema `APIKeyHeader` publicados | ✅ |

| CP-28 | Unitaria · Observabilidad | Métricas para CloudWatch | 5 solicitudes (200, 200, 200, 429, 503) | Heartbeat 1, Solicitudes 5, 4xx 1, 5xx 1, latencias agrupadas; el acumulador se vacía | ✅ |
| CP-29 | Unitaria · Resiliencia | CloudWatch caído | `put_metric_data` lanza excepción | La API no falla | ✅ |
| CP-30 | Integración · Observabilidad | Middleware → CloudWatch | /health, 1 recomendación, 1 sin clave | Se publican 2 solicitudes y 1 error 4xx; /health no cuenta | ✅ |
| CP-31 | Unitaria · Calidad del modelo | Puerta de calidad | Métricas actuales y recall de compra 0 % | Aprueba el actual; rechaza el degradado | ✅ |
| CP-32 | Unitaria · CD | Comandos de despliegue | Versión `abc1234` | Descarga la release, fija `APP_VERSION`, reconstruye y espera `/health` con esa versión; `set -e` | ✅ |
| CP-33 | Unitaria · Monitoreo | Umbrales de alarmas (×3) | Alarmas generadas | 500 ms, 1.500 ms y 5 %; heartbeat ausente = falla | ✅ |
| CP-34 | Unitaria · CD del modelo | Alarmas de rollback | Nombres usados por `deploy.py` | Existen en `infra/monitoreo.py` | ✅ |
| CP-35 | Unitaria · Observabilidad (regresión) | Región del cliente CloudWatch | Sin `AWS_REGION` en el entorno | El cliente usa us-east-1; acepta otra región explícita. Defecto real detectado en AWS por la alarma de heartbeat | ✅ |

## Prueba funcional de punta a punta (EFT)

`e2e/prueba_funcional.py` levanta el sistema real con Docker Compose (RabbitMQ, TensorFlow Serving con el SavedModel del repositorio, API y worker) y lo recorre como la tienda. Corre en el job `imagenes` del pipeline en cada push. Resultado local del 8/12/2026: **10/10** (`docs/evidencias/e2e_funcional.txt`).

| ID | Qué verifica | Resultado |
|---|---|---|
| F-01 | `/health`: modelo TF Serving y RabbitMQ conectados | ✅ |
| F-02 | Top-10 con el modelo real (114 ms, top-1 PROD_2486, igual que en AWS) | ✅ |
| F-03 | Probabilidades en [0,1], decisión y motivos | ✅ |
| F-04 | Orden por relevancia | ✅ |
| F-05 | Filtros Gaming y Consolas, ≤ USD 300 (5 productos) | ✅ |
| F-06 | Sin API Key → 401 | ✅ |
| F-07 | `top_n=500` → 422 | ✅ |
| F-08 | Evento de compra → 202 en `q.interacciones` | ✅ |
| F-09 | El worker persistió el evento y la auditoría | ✅ |
| F-10 | Se detiene TF Serving → vitrina de populares (200, 10 productos, 84 ms) | ✅ |

## Ejecución en AWS (EFT, 8/12/2026)

Evidencias en `docs/evidencias/aws_eft/` (textos y capturas).

| ID | Qué se probó en AWS | Resultado |
|---|---|---|
| AWS-01 | Etapa de calidad del pipeline en `python:3.11-slim` (ruff, bandit, pip-audit, puerta de calidad, 36 pruebas) | ✅ todo aprobado, cobertura 80 % |
| AWS-02 | CD de la release `3b0fcd3` sobre la EP3: SSM, health check por versión, smoke HTTPS público | ✅ top-1 PROD_2486, 331 ms |
| AWS-03 | Release defectuosa `roto-demo` (la API no arranca) | ✅ health check falla en 3 min, rollback automático a `3b0fcd3`, pipeline sale con código 1 |
| AWS-04 | Alarma de heartbeat | ✅ detectó que la API no publicaba métricas (defecto de región); tras la release `56ccab0` volvió a OK |
| AWS-05 | Blue/green del modelo bajo carga (20 usuarios) | ✅ 483 s, nueva configuración en servicio, 0 errores 5XX del endpoint |
| AWS-06 | Auto-scaling del endpoint con carga | ✅ 1 → 3 instancias (23:37:51) |
| AWS-07 | Carga estable, 20 usuarios, 4 min | ✅ 3.640 solicitudes, 0 errores, 15,2 req/s, p95 210 ms (recomendaciones 230 ms) |
| AWS-08 | Dashboard y 7 alarmas de CloudWatch | ✅ datos de API, endpoint y EC2; alarmas en OK al cierre |

## Pruebas de rendimiento (Locust y CloudWatch, contra el sistema desplegado en AWS)

Ejecutadas el 1 de diciembre de 2026 desde la instancia de cuaderno de SageMaker hacia `https://api.<dominio>` (EC2 t3.medium + endpoint ml.m5.large).

| ID | Escenario | Configuración | Criterio | Resultado | Estado |
|---|---|---|---|---|---|
| CP-24 | Carga nominal | 20 usuarios, 5/s, 2 min | p95 < 500 ms, errores < 1 % | 15,1 req/s · p95 260 ms · 0 % errores | ✅ |
| CP-25 | Carga alta | 50 usuarios, 5/s, 5 min | p95 < 500 ms, errores < 1 % | 35,3 req/s · p95 710 ms · 0 % errores | ⚠️ cumple errores, no latencia |
| CP-26 | Auto-scaling | Misma carga alta | El endpoint escala a > 1 instancia | 1 → 3 instancias (08:02 UTC) | ✅ |
| CP-27 | Latencia del endpoint | `smoke_test.py --n 100` + CloudWatch | ModelLatency p95 < 100 ms | p95 14,3 ms (cliente) · 7,7 ms (CloudWatch) | ✅ |

**Optimización aplicada entre corridas (CP-25):** con 1 proceso Uvicorn la carga alta dio p95 1.400 ms, p99 3.100 ms y 0,04 % de errores (502). Con 2 procesos, uno por vCPU, bajó a p95 710 ms, p99 1.800 ms y 0 % de errores. Los archivos son `locust_1worker_*` (antes) y `locust_*` (después).

## Pruebas de interoperabilidad (manuales, con Postman)

`docs/postman_collection.json` recorre el flujo completo: salud → recomendaciones → predicción por lote → evento → estadísticas (el evento aparece procesado por el worker) → casos negativos 401/422.

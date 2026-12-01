# Casos de prueba

Ejecución: `pytest -v` (23 casos, 27 ejecuciones con parámetros). Las pruebas usan artefactos construidos desde una muestra del dataset real y un predictor falso determinista, así corren en segundos y sin AWS. Las pruebas contra el endpoint real son las de carga (CP-24 a CP-26) y `sagemaker/smoke_test.py`.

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
| CP-22 | Integración · **Resiliencia** | Endpoint caído | El predictor lanza excepción | 503 controlado (no 500) | ✅ |
| CP-23 | Integración | Documentación | `GET /openapi.json` y `/docs` | Rutas y esquema `APIKeyHeader` publicados | ✅ |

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

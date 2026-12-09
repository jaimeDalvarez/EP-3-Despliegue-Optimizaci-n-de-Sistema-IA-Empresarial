# Arquitectura desplegada y decisiones técnicas

Este documento complementa el informe técnico final (arc42) con el detalle de los componentes, las decisiones y el glosario.

## 1. Flujo de una recomendación (diagrama de secuencia)

```mermaid
sequenceDiagram
    autonumber
    actor C as Tienda / Postman
    participant K as Caddy (TLS)
    participant A as API FastAPI
    participant S as Endpoint SageMaker<br/>(TF Serving)
    participant R as RabbitMQ
    participant W as Worker
    participant D as SQLite

    C->>K: GET /v1/recomendaciones/USR_04235 (HTTPS, X-API-Key)
    K->>A: proxy HTTP interno
    A->>A: valida API Key y rate limit (token bucket)
    alt en caché (TTL 5 min)
        A-->>C: 200 Top-10 (cache=true)
    else
        A->>A: features de 2.500 candidatos (perfil cliente + producto + contexto)
        A->>S: invoke_endpoint {"instances": [[21 features] × 2.500]} (HTTPS + SigV4/IAM)
        S-->>A: {"predictions": [[P(afinidad), P(conversión)] × 2.500]}
        A->>A: relevancia, umbrales, filtros, motivos
        A-->>C: 200 Top-10 con probabilidades, decisión y motivos
        A--)R: publish prediccion.servida (en segundo plano)
    end
    C->>K: POST /v1/eventos {purchase}
    K->>A: proxy
    A--)R: publish evento.interaccion (persistente, confirmado)
    A-->>C: 202 Accepted
    R--)W: entrega q.interacciones / q.predicciones
    W->>D: INSERT + ack (si falla → q.dead)
```

## 2. Componentes

| Componente | Tecnología | Responsabilidad | Dónde corre |
|---|---|---|---|
| Modelo | MLP TensorFlow (64-32-16, 2 salidas sigmoid) | P(afinidad), P(conversión) | Endpoint SageMaker `ml.m5.large`, imagen oficial TF Serving |
| API REST | FastAPI + Uvicorn | Seguridad, features, invocación, ranking, explicación, OpenAPI | EC2 `t3.medium` (Docker) |
| Mensajería | RabbitMQ 3.13 (exchange topic + DLX) | Desacoplar ingesta y auditoría de la respuesta | EC2 (Docker) |
| Worker | Python + pika | Persistir eventos y predicciones con ack manual | EC2 (Docker) |
| Dashboard | Streamlit | Visualización para negocio; consume solo la API | EC2 (Docker) |
| Proxy | Caddy | HTTPS automático (Let's Encrypt), cabeceras de seguridad | EC2 (Docker) |
| Observabilidad | CloudWatch + métricas de la API | Invocaciones, latencia, errores, CPU/memoria, logs | AWS |

## 3. Decisiones (para IE6 e IE8)

**¿Por qué SageMaker real-time con TensorFlow Serving?**
* Servidor de modelos administrado: AWS gestiona la instancia, los parches, los health checks y los logs. Solo entregamos el SavedModel.
* Imagen oficial de TF Serving: sin código propio dentro del contenedor y sin dependencias que instalar al arrancar, así el despliegue no falla por eso.
* Endpoint siempre activo: sin el *cold start* de ~2 s que el EP1 detectó en Lambda. El requisito del caso es < 500 ms.
* Auto-scaling nativo (Application Auto Scaling) por invocaciones por instancia, de 1 a 3 instancias.
* Alternativas evaluadas: **Serverless Inference** (más barato con tráfico esporádico, pero con cold start), **Lambda** (descartado en EP2 por la latencia) y **contenedor propio en ECS** (más control, pero más operación).

**¿Por qué el preprocesamiento va en la API y no en el endpoint?**
* Las features dependen de perfiles (clientes y productos, ~2,5 MB) que se actualizan con cada reentrenamiento. La API los carga una vez y arma los 2.500 candidatos en ~20 ms.
* El endpoint queda como un servicio puro de inferencia, fácil de escalar y reemplazar.
* El mismo módulo `shopfast/features.py` se usa al entrenar y al servir: no hay *training/serving skew*. Lo verifica CP-05.

**¿Por qué RabbitMQ?**
* Lo pide la pauta y materializa el patrón Event-Driven del EP2 (allí diseñado con SNS→SQS).
* Exchange *topic*: una ruta para eventos de la tienda y otra para auditoría. Se pueden agregar consumidores (por ejemplo, reentrenamiento) sin tocar la API.
* Mensajes persistentes, confirmación del broker, ack manual y cola de mensajes muertos (`q.dead`).
* Si RabbitMQ cae, la API sigue recomendando. Solo `/v1/eventos` responde 503 para que el cliente reintente.

**¿Por qué EC2 + Docker Compose y no ECS Fargate (diseño EP2)?**
* AWS Academy limita servicios y presupuesto. Una EC2 con Compose despliega los mismos contenedores (mismas imágenes y Dockerfiles) con una fracción de la configuración.
* La migración a ECS es directa: cada servicio de `docker-compose.yml` es una *task definition*. Se documenta como trabajo futuro.

**Cambio de modelo respecto del EP1 (SVD → red neuronal multietiqueta).** SVD solo predice un rating. La red estima por separado la afinidad y la probabilidad de compra, e incorpora contexto (hora, día, precio relativo al presupuesto del cliente). Eso habilita decisiones de negocio distintas: portada, incentivo o sugerencia.

## 4. Seguridad

| Control | Implementación |
|---|---|
| Autenticación | `X-API-Key` (varias claves, una por consumidor); dashboard con contraseña |
| Autorización a AWS | Rol de instancia (LabInstanceProfile/LabRole): sin llaves de acceso en el código ni en `.env` |
| Cifrado en tránsito | TLS 1.2/1.3 con Let's Encrypt (Caddy) hacia el cliente; HTTPS + firma SigV4 hacia SageMaker |
| Rate limiting | Token bucket por clave: 100 req/min por defecto (HTTP 429 + `Retry-After`) |
| Validación de entrada | Pydantic: rangos, regex de IDs, dominio de `interaction_type`, máximo 500 ítems por lote |
| Superficie expuesta | Solo 80/443 públicos; API, dashboard y consola de RabbitMQ ligados a `127.0.0.1` |
| Contenedores | Imágenes slim, usuario no root (UID 10001) |
| Secretos | `.env` fuera de git (`.gitignore`); `.env.example` sin valores reales |
| Cabeceras | HSTS, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`; `X-Request-ID` para trazabilidad |
| Resiliencia | Reintentos de boto3 (3, modo estándar), timeouts, 503 controlado, DLQ |

## 5. Costos (us-east-1, on-demand)

| Recurso | Tarifa | 24/7 al mes | Demo (4 h) |
|---|---|---|---|
| Endpoint SageMaker `ml.m5.large` × 1 | USD 0,115/h | ~USD 84 | USD 0,46 |
| EC2 `t3.medium` | USD 0,0416/h | ~USD 30 | USD 0,17 |
| EBS 20 GB gp3, S3, CloudWatch | — | ~USD 4 | ~0 |
| **Total base** | | **~USD 118** | **~USD 0,63** |
| Pico con auto-scaling (3 instancias) | +USD 0,23/h | solo en horas de pico | |

Queda dentro del presupuesto de USD 200/mes del caso. Para optimizar: Savings Plan de SageMaker (descuento por compromiso de 1 o 3 años), Serverless Inference fuera de horario o `ml.c5.large` si la CPU es el cuello de botella. Verifique las tarifas en la [calculadora de AWS](https://calculator.aws/) antes de la entrega.

## 6. Oportunidades de optimización (IE10/IE11)

**Aplicada y medida:** API con 2 procesos Uvicorn (uno por vCPU). Con 50 usuarios, p50 83 → 43 ms, p95 1.400 → 710 ms, p99 3.100 → 1.800 ms y errores 0,04 % → 0 %.

| Observación medida | Mejora propuesta | Impacto esperado |
|---|---|---|
| Cada Top-10 puntúa los 2.500 productos (JSON de ~0,7 MB) | Generación de candidatos: preseleccionar ~300 por afinidad de categoría y popularidad | −80 % de payload y latencia de inferencia |
| El endpoint responde en 3–8 ms con < 8 % de CPU, pero la API llega a p95 710 ms con 50 usuarios | Réplicas de la API detrás de un ALB (diseño EP2) o una instancia c-family, con caché y rate limit compartidos en Redis | p95 < 500 ms con 50+ usuarios |
| 66 % de aciertos de caché en la prueba en AWS | TTL por segmento y precálculo nocturno del Top-10 de clientes frecuentes | Menos invocaciones = menos costo |
| AUC de conversión 0,55 (techo del dataset) | Variables de sesión (secuencia de clics), recencia y precio relativo a la categoría | Mejor recall de compra |
| Umbral fijo calibrado offline | Monitorear drift (PSI) y recalibrar umbrales con los eventos que guarda el worker | Mejora continua |
| Reentrenamiento manual | Pipeline semanal (SageMaker Pipelines) con los eventos de `q.interacciones` | Modelo vigente |

## 7. Cambios de la EFT

* **CI/CD completo** (`.github/workflows/ci-cd.yml` y `modelo.yml`): build, lint, SAST, auditoría de dependencias, pruebas, prueba funcional E2E, despliegue con aprobación manual y rollback automático. Diagrama: `docs/diagramas/pipeline_cicd.png`.
* **Blue/green del modelo** (`sagemaker/deploy.py --blue-green`) con rollback por las alarmas `shopfast-endpoint-latencia-p95` y `shopfast-endpoint-errores-5xx`.
* **Observabilidad** (`shopfast/observabilidad.py`, `infra/monitoreo.py`): métricas `ShopFast/API`, dashboard `ShopFast-Operacion` y 7 alarmas.
* **Fallback** (`Recomendador.populares`): si el endpoint falla, la API responde 200 con los productos más populares que más convierten.
* **Dependencias**: FastAPI 0.165 (Starlette 1.10), Requests 2.34 y Streamlit 1.68 (Pillow 13) tras los hallazgos de pip-audit.
* **Diagramas C4 en sus 4 niveles**, despliegue y flujos de runtime: `docs/diagramas/` (fuente en `generar.py`).

## 8. Glosario

| Término | Significado en este proyecto |
|---|---|
| AIaaS | Inteligencia artificial como servicio: aquí, SageMaker sirve el modelo y AWS gestiona la infraestructura |
| Afinidad | Probabilidad de que el cliente valore el producto con 4 o más (`is_high_rating`) |
| Conversión | Probabilidad de que el cliente agregue al carro o compre (`is_conversion`) |
| Blue/green | Despliegue con dos flotas: la nueva (green) recibe el tráfico y la anterior (blue) queda lista para volver |
| Cold start | Demora del primer llamado cuando el servicio estaba apagado (2 s en Lambda, EP1) |
| DLQ | Cola de mensajes muertos (`q.dead`): recibe los mensajes inválidos |
| Fallback | Respuesta de respaldo: Top-N de productos populares si el modelo no responde |
| Fuga de datos | Usar información de la etiqueta al calcular variables; se evita con perfiles fuera de pliegue |
| Heartbeat | Métrica que la API publica cada minuto; si falta, la API está caída |
| Horneado | Minutos en que SageMaker observa la flota nueva antes de retirar la anterior |
| Lift@10 % | Cuántas veces más positivos hay en el 10 % mejor puntuado que en el promedio |
| p95 | Latencia bajo la cual queda el 95 % de las solicitudes |
| Puerta de calidad | Métricas mínimas que un modelo debe cumplir para desplegarse |
| Release | Paquete inmutable de la aplicación identificado por el SHA del commit |
| SavedModel | Formato de TensorFlow que TF Serving carga sin código adicional |
| Training/serving skew | Diferencia entre las variables al entrenar y al servir; se evita con el mismo módulo |

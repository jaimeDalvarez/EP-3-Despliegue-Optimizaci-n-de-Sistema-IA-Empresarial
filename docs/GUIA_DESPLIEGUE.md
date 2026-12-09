# Guía de despliegue en AWS Academy (paso a paso)

Tiempo total la primera vez: ~1 hora. Las siguientes veces, ~15 minutos (sección 6).

> Región: **us-east-1**. Rol: **LabRole** (el de AWS Academy; no se crean roles nuevos).

## 0. Pipeline CI/CD (EFT): configuración única en GitHub

El repositorio tiene dos workflows en `.github/workflows/`:

| Workflow | Se dispara con | Jobs |
|---|---|---|
| `ci-cd.yml` | push a `main`, pull request o a mano | `calidad` (ruff, bandit, pip-audit, pytest, puerta de calidad) → `imagenes` (build, Trivy, prueba funcional E2E) → `desplegar` (EC2 vía SSM con rollback) |
| `modelo.yml` | push que cambia `artifacts/model/**` o a mano | `validar` (puerta de calidad) → `desplegar-modelo` (blue/green en SageMaker con rollback por alarma) |

`calidad` e `imagenes` corren siempre. Los jobs de despliegue necesitan:

1. **Settings → Environments → New environment** `produccion` → **Required reviewers**: Lucas y Jaime (aprobación manual).
2. **Settings → Secrets and variables → Actions → Secrets** (se renuevan en cada sesión del Learner Lab: *AWS Details → AWS CLI → Show*):
   * `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`
   * `SHOPFAST_API_KEY`: la clave de Postman de `infra/.env.generado` (para el smoke test público). En `API_KEYS` cada entrada es `clave:límite`; el secret lleva solo la clave, sin `:límite`.
3. **Variables**: `DESPLIEGUE_HABILITADO` = `true` mientras el laboratorio esté encendido; `false` al apagarlo (así un push no intenta desplegar sin AWS).
4. Para desplegar: push a `main`, aprobar en la pestaña **Actions**. Para volver atrás: **Actions → ci-cd → Run workflow → rollback ✔**.

**Monitoreo** (una vez por sesión, después de lanzar la EC2 y el endpoint; el pipeline también lo ejecuta):

```bash
python infra/monitoreo.py                       # dashboard ShopFast-Operacion + 7 alarmas
python infra/monitoreo.py --email tu@correo.cl  # opcional: avisos por correo (confirmar la suscripción)
```

**Actualizar el modelo sin cortar el servicio:** `python sagemaker/deploy.py --blue-green` (o el workflow `modelo`).

## Ruta automatizada (la que se usó el 1/12/2026)

1. Learner Lab → **Start Lab** → **AWS** → SageMaker AI → *Notebook instances* → **Create**: nombre `shopfast`, `ml.t3.medium`, rol `LabRole`.
2. **Open JupyterLab**, arrastre `ShopFast_EP3.zip` y, en una terminal:
   ```bash
   cd ~/SageMaker && unzip -q ShopFast_EP3.zip && cd ShopFast_EP3
   nohup bash infra/run_all.sh > run_all.log 2>&1 &
   ```
   `run_all.sh` instala TensorFlow (las instancias Amazon Linux 2023 no lo traen) y ejecuta el notebook completo: entrenamiento, evaluación, exportación, despliegue del endpoint (~3 min), prueba y auto-scaling. Después lanza la EC2 con `infra/lanzar_ec2.py`, que crea el security group, genera las claves en `infra/.env.generado` e instala todo con *user data*. La API queda en HTTPS en ~6 minutos.
3. Para cambiar el código de la EC2 sin SSH: `python infra/actualizar_app.py --servicios api` (usa Systems Manager).

Las secciones siguientes explican el mismo proceso paso a paso, por si prefiere hacerlo a mano.

---

## 1. Entrenar y exportar el modelo (SageMaker Studio)

1. Inicie el Learner Lab (**Start Lab**) y abra **SageMaker AI → Studio → JupyterLab**.
2. En una terminal de JupyterLab:
   ```bash
   git clone https://github.com/<usuario>/<repo>.git ShopFast && cd ShopFast
   ```
   (o suba el zip del repositorio y descomprímalo).
3. Abra `modelo_IA_ShopFast.ipynb` y ejecute las secciones **1 a 11** (≈ 2 minutos).
   * Al terminar deben existir `artifacts/model/1/saved_model.pb` y `artifacts/serving/metrics.json`.
   * **Captura para el informe:** tabla de métricas (sección 9), líneas base (9.1), importancia (10) y el Top-10 local (11.1).

## 2. Desplegar el endpoint de SageMaker

4. Ejecute la sección **12** del notebook (o en la terminal: `python sagemaker/deploy.py`).
   * Tarda entre 5 y 10 minutos. Debe terminar en `Endpoint listo: shopfast-endpoint`.
   * Si falla, el script imprime el log de CloudWatch del contenedor.
5. Prueba del endpoint (sección 12.1, primera celda):
   ```bash
   python sagemaker/smoke_test.py --endpoint-name shopfast-endpoint --n 100
   ```
   **Captura:** solicitud/respuesta cruda, latencias p50/p95/p99 y el Top-10 servido por el endpoint.
6. Auto-scaling (segunda celda):
   ```bash
   python sagemaker/autoscaling.py --endpoint-name shopfast-endpoint --min 1 --max 3 --target 70
   ```
   Si AWS Academy responde `AccessDenied`, el rol no lo permite: deje la captura del error y documente la política en el informe (ya está definida en el script).
7. **Captura de consola:** SageMaker AI → Inference → Endpoints → `shopfast-endpoint` (estado *InService*, instancia, configuración).

## 3. Lanzar la EC2 para la API, el dashboard y RabbitMQ

8. EC2 → **Launch instance**:
   | Campo | Valor |
   |---|---|
   | Nombre | `shopfast-app` |
   | AMI | Amazon Linux 2023 |
   | Tipo | `t3.medium` (2 vCPU, 4 GB) |
   | Key pair | `vockey` |
   | Security group | Entrada: SSH 22 (*My IP*), HTTP 80 y HTTPS 443 (*Anywhere*) |
   | Almacenamiento | 20 GB gp3 |
   | Advanced details → IAM instance profile | **LabInstanceProfile** (da acceso a SageMaker sin llaves) |
   | Advanced details → User data | pegue el contenido de `infra/ec2_setup.sh` |
9. Espere 2–3 minutos y conéctese (descargue `labsuser.pem` desde *AWS Details* del Learner Lab):
   ```bash
   chmod 400 labsuser.pem
   ssh -i labsuser.pem ec2-user@<IP-PUBLICA>
   ```

## 4. Configurar y levantar los servicios

10. En la EC2:
    ```bash
    git clone https://github.com/<usuario>/<repo>.git shopfast && cd shopfast
    cp .env.example .env
    python3 -c "import secrets;[print(secrets.token_urlsafe(24)) for _ in range(4)]"   # genera claves
    nano .env
    ```
    * `DOMINIO`: la IP pública con guiones + `.sslip.io`. Ej.: IP `54.91.10.22` → `54-91-10-22.sslip.io`.
    * `API_KEYS`: tres claves (dashboard, Postman, Locust:100000). `DASHBOARD_API_KEY` = la primera, **sin** el `:600`.
    * `DASHBOARD_PASSWORD` y `RABBITMQ_PASS`: contraseñas nuevas.
11. Levante todo:
    ```bash
    docker compose up -d --build
    docker compose ps                       # api (healthy), rabbitmq (healthy), worker, dashboard, caddy
    curl -s localhost:8000/health           # "modelo": "sagemaker:shopfast-endpoint"
    ```
12. Si la API muestra `NoCredentialsError` en `docker compose logs api`, los contenedores no alcanzan las credenciales de la instancia. Ejecute en **CloudShell**:
    ```bash
    aws ec2 modify-instance-metadata-options --instance-id <ID> --http-put-response-hop-limit 2 --http-endpoint enabled
    ```
    y luego `docker compose restart api`.
13. Abra en el navegador:
    * `https://api.<DOMINIO>/docs` → Swagger (candado verde = TLS válido).
    * `https://dashboard.<DOMINIO>` → dashboard (pide la contraseña).

    **Capturas:** Swagger, cada pestaña del dashboard y el certificado TLS (clic en el candado).

## 5. Pruebas y evidencias

14. **Postman:** importe `docs/postman_collection.json` y defina las variables `baseUrl` = `https://api.<DOMINIO>` y `apiKey`. Ejecute la colección (Runner). **Captura:** resultados con los códigos 200/202/401/422/429.
15. **Pruebas automáticas** (en SageMaker Studio o en su PC):
    ```bash
    pip install -r requirements-dev.txt && pytest -v
    ```
    **Captura:** `27 passed`.
16. **Prueba de carga** (desde SageMaker Studio o su PC, no desde la misma EC2):
    ```bash
    export SHOPFAST_API_KEY=<clave-de-locust>
    locust -f load_tests/locustfile.py --host https://api.<DOMINIO> --headless -u 50 -r 5 -t 5m \
           --csv docs/evidencias/locust --html docs/evidencias/locust.html
    python load_tests/resumen.py docs/evidencias/locust_stats.csv
    ```
    Para evidenciar el auto-scaling, repita con `-u 200 -r 20 -t 10m` y observe en la consola cómo sube el número de instancias.
17. **CloudWatch** (espere 2 minutos tras la carga):
    ```bash
    python sagemaker/cloudwatch_report.py --endpoint-name shopfast-endpoint --horas 2
    ```
    Genera `docs/evidencias/cloudwatch_shopfast-endpoint.png` y `.csv`. Capture también CloudWatch → Log groups → `/aws/sagemaker/Endpoints/shopfast-endpoint`.
18. **RabbitMQ** (opcional, buena evidencia de la comunicación distribuida): desde su PC
    ```bash
    ssh -i labsuser.pem -L 15672:localhost:15672 ec2-user@<IP-PUBLICA>
    ```
    y abra `http://localhost:15672` (usuario y contraseña de `.env`). **Captura:** exchange `shopfast`, colas `q.interacciones`, `q.predicciones` y `q.dead`.

## 6. Cuidar el crédito y preparar la presentación

### Checklist para dejar el sistema operativo y registrar evidencias (~1 hora)

1. Start Lab → SageMaker notebook → `nohup bash infra/run_all.sh > run_all.log 2>&1 &` (endpoint + EC2, ~20 min) o, si el notebook ya tiene el modelo entrenado, `python sagemaker/deploy.py && python sagemaker/autoscaling.py && python infra/lanzar_ec2.py`.
2. `python infra/monitoreo.py` y abrir el dashboard de CloudWatch en una pestaña.
3. Actualizar los secrets de GitHub con las credenciales nuevas, `DESPLIEGUE_HABILITADO=true`, y hacer un push pequeño para que el pipeline despliegue; guardar captura de la ejecución en verde en `docs/evidencias/`.
4. Pestañas en orden: consola SageMaker (endpoint) · consola EC2 · Swagger `https://api.<IP>.sslip.io/docs` · dashboard · Postman con la colección · CloudWatch `ShopFast-Operacion` · GitHub Actions.
5. Generar tráfico 10 minutos (Runner de Postman o `locust -u 10 -t 5m`) y capturar el dashboard `ShopFast-Operacion` de CloudWatch.
6. Plan B: `PREDICTOR=tfserving docker compose --profile local up -d --build` en el PC.
7. Al terminar: `python sagemaker/cleanup.py`, detener la EC2 y `DESPLIEGUE_HABILITADO=false`.


* **Al terminar cada sesión:** `python sagemaker/cleanup.py` (borra el endpoint) y detenga la EC2. El endpoint cobra por hora aunque nadie lo use.
* **El día de la presentación** (empiece 1 hora antes):
  1. Start Lab → en Studio: `python sagemaker/deploy.py` (8 min) y `python sagemaker/autoscaling.py`.
  2. Inicie la EC2. **La IP pública cambia** al reiniciar: actualice `DOMINIO` en `.env` y ejecute `docker compose up -d`.
  3. Abra Swagger, el dashboard y Postman y verifique un Top-10.
  4. **Plan B** si AWS falla: en su PC, `PREDICTOR=tfserving` en `.env` y `docker compose --profile local up -d --build` (el mismo TensorFlow Serving, local).

## Problemas frecuentes

| Síntoma | Causa | Solución |
|---|---|---|
| `no SavedModel bundles found!` | Se empaquetó un `.keras` | Ejecute la sección 11 del notebook y use `sagemaker/deploy.py` |
| Endpoint *Failed* por versión | La imagen de TF Serving es más antigua que el TF del notebook | `python sagemaker/deploy.py --tf-version 2.19` |
| API 503 "Modelo no disponible" | Endpoint borrado o credenciales vencidas | `aws sagemaker describe-endpoint --endpoint-name shopfast-endpoint`; redesplegar |
| Navegador advierte certificado | Let's Encrypt no emitió | Revise `docker compose logs caddy`; como respaldo, descomente `tls internal` en `infra/Caddyfile` |
| Locust con muchos 429 | Usa una clave con el límite estándar | Use la clave con sufijo `:100000` |
| Dashboard "No se pudo conectar" | La API no levantó | `docker compose logs api` |

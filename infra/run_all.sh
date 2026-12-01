#!/bin/bash
# Ejecuta todo el flujo en una instancia de cuaderno de SageMaker:
#   entrenamiento + evaluación + exportación + despliegue del endpoint + pruebas + auto-scaling
#   y luego lanza la EC2 con la API, el dashboard y RabbitMQ.
# Uso (en la terminal de JupyterLab):
#   cd ~/SageMaker/ShopFast_EP3 && nohup bash infra/run_all.sh > run_all.log 2>&1 &
set -e
cd "$(dirname "$0")/.."

# Entorno conda con TensorFlow; las instancias Amazon Linux 2023 no lo traen: se instala en el entorno python3
ENV_PY=/home/ec2-user/anaconda3/envs/tensorflow2_p310/bin/python
[ -x "$ENV_PY" ] || ENV_PY=/home/ec2-user/anaconda3/envs/python3/bin/python
KERNEL=python3   # kernel nativo del mismo entorno (ipykernel)
echo "Kernel: $KERNEL ($ENV_PY)"
"$ENV_PY" -c "import tensorflow" 2>/dev/null || "$ENV_PY" -m pip install -q tensorflow-cpu 2>&1 | tail -2
"$ENV_PY" -m pip install -q scikit-learn pandas matplotlib boto3 sagemaker seaborn nbconvert nbclient ipykernel locust tabulate 2>&1 | tail -2
"$ENV_PY" -c "import tensorflow as tf, sklearn, pandas; print('TF', tf.__version__, '| sklearn', sklearn.__version__, '| pandas', pandas.__version__)"

echo "=== 1/2 Notebook: entrenamiento, evaluación y despliegue ($(date)) ==="
"$ENV_PY" -m nbconvert --to notebook --execute --inplace \
  --ExecutePreprocessor.timeout=3600 --ExecutePreprocessor.kernel_name="$KERNEL" modelo_IA_ShopFast.ipynb

echo "=== 2/2 EC2 de la aplicación ($(date)) ==="
"$ENV_PY" infra/lanzar_ec2.py
echo "=== FIN ($(date)) ==="

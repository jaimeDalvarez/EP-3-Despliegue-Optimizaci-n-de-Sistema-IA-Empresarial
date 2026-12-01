#!/bin/bash
# Ajusta DOMINIO en .env a la IP pública actual (cambia cada vez que la EC2 se reinicia)
# y levanta los servicios. Uso: cd /opt/shopfast && sudo bash infra/actualizar_dominio.sh
set -euo pipefail
cd "$(dirname "$0")/.."
TOKEN=$(curl -s -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
IP=$(curl -s -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/public-ipv4)
DOM="${IP//./-}.sslip.io"
sed -i "s/^DOMINIO=.*/DOMINIO=${DOM}/" .env
docker compose up -d --build
echo "API:       https://api.${DOM}/docs"
echo "Dashboard: https://dashboard.${DOM}"

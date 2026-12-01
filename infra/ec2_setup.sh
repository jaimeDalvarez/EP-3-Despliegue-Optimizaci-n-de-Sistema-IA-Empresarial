#!/bin/bash
# Preparación de la EC2 (Amazon Linux 2023). Puede pegarse como "User data" al lanzar
# la instancia o ejecutarse con: sudo bash infra/ec2_setup.sh
set -euo pipefail

dnf install -y docker git
systemctl enable --now docker
usermod -aG docker ec2-user

# Plugins de Docker: compose y buildx (AL2023 no los trae)
ARCH=$(uname -m)
mkdir -p /usr/local/lib/docker/cli-plugins
curl -fsSL "https://github.com/docker/compose/releases/latest/download/docker-compose-linux-${ARCH}" \
  -o /usr/local/lib/docker/cli-plugins/docker-compose
BUILDX_VER=$(curl -fsSL https://api.github.com/repos/docker/buildx/releases/latest | grep -m1 '"tag_name"' | cut -d'"' -f4)
BX_ARCH=$([ "$ARCH" = "aarch64" ] && echo arm64 || echo amd64)
curl -fsSL "https://github.com/docker/buildx/releases/download/${BUILDX_VER}/buildx-${BUILDX_VER}.linux-${BX_ARCH}" \
  -o /usr/local/lib/docker/cli-plugins/docker-buildx
chmod +x /usr/local/lib/docker/cli-plugins/*

docker compose version && docker buildx version
echo "Listo. Cierre la sesión SSH y vuelva a entrar para usar docker sin sudo."

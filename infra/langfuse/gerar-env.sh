#!/usr/bin/env bash
# Gera o .env do Langfuse com senhas aleatórias, para colar na aba Environment do Easypanel.
# Uso: ./gerar-env.sh https://langfuse.seu-dominio.com
# Rode UMA vez, antes do primeiro deploy: Postgres e ClickHouse gravam a senha no volume na primeira
# subida, e gerar outra depois faz o Langfuse falhar com "password authentication failed".
# Só hex nas senhas: a do Postgres entra numa URL de conexão e não pode ter caracteres especiais.
set -euo pipefail

url="${1:?uso: $0 https://langfuse.seu-dominio.com}"
hex() { openssl rand -hex "$1"; }

cat <<ENV
NEXTAUTH_URL=${url%/}
NEXTAUTH_SECRET=$(hex 32)
SALT=$(hex 32)
ENCRYPTION_KEY=$(hex 32)
POSTGRES_PASSWORD=$(hex 24)
CLICKHOUSE_PASSWORD=$(hex 24)
MINIO_ROOT_PASSWORD=$(hex 24)
REDIS_AUTH=$(hex 24)
LANGFUSE_IMAGE_TAG=4.88.0
TELEMETRY_ENABLED=false
AUTH_DISABLE_SIGNUP=false
ENV

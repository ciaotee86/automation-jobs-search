#!/usr/bin/env bash
set -euo pipefail

echo "[api_entrypoint] Applying Alembic database migrations..."
alembic -c backend/alembic.ini upgrade head

echo "[api_entrypoint] Running idempotent seed..."
python -m backend.db.seed --with-project-sources

echo "[api_entrypoint] Starting Uvicorn API server..."
exec uvicorn backend.apps.api.main:app \
  --host 0.0.0.0 \
  --port "${PORT:-8000}" \
  --proxy-headers \
  --forwarded-allow-ips "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.1" \
  "$@"

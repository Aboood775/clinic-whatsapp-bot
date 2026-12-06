#!/bin/sh
set -e
echo "==> applying database migrations"
alembic upgrade head
echo "==> seeding clinic config (idempotent)"
python -m scripts.seed
echo "==> starting server"
# Single worker on purpose: the scheduler and rate limiter live in-process.
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips="*"

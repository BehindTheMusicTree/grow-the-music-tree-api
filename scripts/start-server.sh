#!/bin/bash
set -e

log () {
    echo "[start-server] $1"
}

log "Starting the api container..."

DB_HOST_PORT=$(python3 -c "
from urllib.parse import urlparse
import os
u = urlparse(os.environ['DATABASE_URL'])
print(u.hostname or '', u.port or 5432)
")
DB_HOST=$(echo "$DB_HOST_PORT" | cut -d' ' -f1)
DB_PORT=$(echo "$DB_HOST_PORT" | cut -d' ' -f2)

log "Waiting for the database..."
bash "$(dirname "$0")/wait-for-postgres-db.sh" "$DB_HOST" "$DB_PORT" 20 2

log "Running Django system checks..."
python3 manage.py check

log "Checking migrations are applied..."
python3 manage.py migrate --check

log "Starting Gunicorn..."
# Fixed thresholds: glibc otherwise raises them after large frees and keeps the freed heap in the worker.
export MALLOC_TRIM_THRESHOLD_=131072 MALLOC_MMAP_THRESHOLD_=131072
exec gunicorn grow.wsgi:application \
    --config scripts/gunicorn_conf.py \
    --bind "0.0.0.0:${APP_PORT:-8000}" \
    --workers "${GUNICORN_WORKERS:-2}" \
    --timeout "${GUNICORN_TIMEOUT:-120}" \
    --access-logfile=- \
    --access-logformat='%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" duration_seconds=%(L)s' \
    --error-logfile=- \
    --log-level=info

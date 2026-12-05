#!/bin/sh
set -e
# Apply migrations (under an advisory lock) and clear stale webhook leases.
python -m app.core.migrate
exec uvicorn app.main:app \
  --host 0.0.0.0 --port 8080 \
  --workers "${WEB_CONCURRENCY:-4}" \
  --loop uvloop --http httptools \
  --no-access-log --no-server-header \
  --timeout-graceful-shutdown 5

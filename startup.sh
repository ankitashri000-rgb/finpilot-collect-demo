#!/bin/sh
set -eu
exec python -m uvicorn app.main:app --app-dir src/backend --host 0.0.0.0 --port 8000 --workers 1 --proxy-headers --forwarded-allow-ips='*'

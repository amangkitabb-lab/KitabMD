#!/bin/sh
set -eu
DATA_DIR="${DATA_DIR:-/app/data}"
mkdir -p "$DATA_DIR"
chown appuser:appuser "$DATA_DIR"
exec gosu appuser sh -c 'exec uvicorn main:app --host 0.0.0.0 --port "${PORT:-10000}" --workers 1 --proxy-headers'

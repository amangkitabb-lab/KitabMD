#!/bin/sh
set -eu
cd "$(dirname "$0")"
[ -e .env ] || cp .env.example .env
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
exec python -m uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1

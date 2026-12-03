#!/usr/bin/env bash
# Start the FastAPI backend + all data workers on http://127.0.0.1:8000
set -euo pipefail
cd "$(dirname "$0")/../backend"
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt
fi
exec .venv/bin/python -m kqt.main

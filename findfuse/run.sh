#!/usr/bin/env bash
# Start FindFuse.  Usage: ./run.sh   (PORT=8080 ./run.sh)
set -euo pipefail
cd "$(dirname "$0")"
PY="$(command -v python3 || command -v python)"
"$PY" -m pip install -r requirements.txt --quiet
echo "→ FindFuse on http://localhost:${PORT:-8000}"
exec "$PY" -m uvicorn app.main:app --host 0.0.0.0 --reload --port "${PORT:-8000}"

#!/usr/bin/env bash
# LocalMind Engine — one-command start for Linux / macOS.
#   ./start.sh                 -> http://127.0.0.1:11434
#   ./start.sh --port 8080     -> extra arguments are passed to `localmind serve`
set -euo pipefail
cd "$(dirname "$0")"

PY=""
for candidate in ".venv/bin/python" ".venv/Scripts/python.exe" python3.12 python3.11 python3.10 python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 && \
     "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
    PY="$candidate"
    break
  fi
done
if [ -z "$PY" ]; then
  echo "[LocalMind] Python 3.10+ was not found." >&2
  echo "            Debian/Ubuntu: sudo apt install python3 python3-venv python3-pip" >&2
  exit 1
fi

if ! "$PY" -c 'import importlib.util as u, sys; sys.exit(0 if all(u.find_spec(m) for m in ("fastapi", "uvicorn", "llama_cpp", "huggingface_hub", "typer", "rich", "psutil", "dotenv")) else 1)' >/dev/null 2>&1; then
  echo "[LocalMind] Dependencies are missing — installing from requirements.txt (first run only)..."
  "$PY" -m pip install -r requirements.txt || "$PY" -m pip install --user -r requirements.txt || {
    echo "[LocalMind] pip install failed. On Debian/Ubuntu 23.04+ create a virtual environment first:" >&2
    echo "            $PY -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt" >&2
    exit 1
  }
fi

echo "[LocalMind] Starting LocalMind Engine — open http://127.0.0.1:11434 in your browser"
exec "$PY" cli.py serve "$@"

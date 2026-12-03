#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "Creating virtual environment (.venv)..."
  python3 -m venv .venv
fi

source .venv/bin/activate
echo "Installing dependencies..."
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt

PORT="${PORT:-8000}"
echo ""
echo "========================================================="
echo "  BGGI Qualification Tracker running at:"
echo "  http://127.0.0.1:${PORT}"
echo "========================================================="
echo ""

# Open default browser automatically on macOS / Linux if available
if command -v open >/dev/null 2>&1; then
  (sleep 1 && open "http://127.0.0.1:${PORT}") &
elif command -v xdg-open >/dev/null 2>&1; then
  (sleep 1 && xdg-open "http://127.0.0.1:${PORT}") &
fi

exec uvicorn app:app --host 127.0.0.1 --port "${PORT}"

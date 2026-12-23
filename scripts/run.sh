#!/usr/bin/env sh
# macOS / Linux: start the server for your network.
cd "$(dirname "$0")/.." && . .venv/bin/activate && exec uvicorn app.main:app --host 0.0.0.0 --port 8000

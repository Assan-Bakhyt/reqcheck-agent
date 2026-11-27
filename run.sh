#!/usr/bin/env bash
# ReqCheck: one command for macOS / Linux.
#   ./run.sh <requirements file> [report file]
#   ./run.sh docs/requirements.pdf reports/report.md
# First run creates .venv, installs dependencies and creates .env (paste your key there).
set -e
cd "$(dirname "$0")"

if [ -z "$1" ]; then
  echo "Usage: ./run.sh <requirements file> [report file]"
  echo "Example: ./run.sh docs/requirements.pdf reports/report.md"
  exit 2
fi
IN="$1"
OUT="${2:-reports/report.md}"

PY=python3
command -v "$PY" >/dev/null 2>&1 || { echo "[ReqCheck] Python 3.10+ not found: https://www.python.org/downloads/"; exit 1; }
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || { echo "[ReqCheck] Python 3.10 or newer is required."; exit 1; }

if [ ! -x .venv/bin/python ]; then
  echo "[ReqCheck] Creating virtual environment..."
  "$PY" -m venv .venv
fi
echo "[ReqCheck] Checking dependencies (first run 1-3 minutes)..."
.venv/bin/python -m pip install --disable-pip-version-check -q --prefer-binary -r requirements.txt > install_log.txt 2>&1 \
  || { echo "[ReqCheck] pip install failed, see install_log.txt"; tail -30 install_log.txt; exit 1; }

if [ ! -f .env ]; then
  cp .env.example .env
  echo "[ReqCheck] Created .env. Paste your key into LLM_API_KEY= in .env and run the command again."
  exit 1
fi

exec .venv/bin/python -m reqcheck "$IN" "$OUT"

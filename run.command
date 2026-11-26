#!/usr/bin/env bash
# ReqCheck: запуск веб-интерфейса на macOS / Linux
cd "$(dirname "$0")" || exit 1

PY=python3
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "[ReqCheck] Python 3.10+ not found. Install it: https://www.python.org/downloads/"
  read -r -n1 -p "Press any key..."; exit 1
fi
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "[ReqCheck] Python 3.10 or newer is required."
  read -r -n1 -p "Press any key..."; exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "[ReqCheck] Creating virtual environment..."
  "$PY" -m venv .venv || exit 1
fi
echo "[ReqCheck] Checking dependencies (first run 1-3 minutes)..."
.venv/bin/python -m pip install --disable-pip-version-check --upgrade pip > install_log.txt 2>&1
.venv/bin/python -m pip install --disable-pip-version-check --prefer-binary -r requirements.txt >> install_log.txt 2>&1 || { echo "[ReqCheck] pip install failed, see install_log.txt"; tail -30 install_log.txt; exit 1; }

if [ ! -f .env ]; then
  cp .env.example .env
  echo "[ReqCheck] Created .env. Paste your key into LLM_API_KEY= and save."
  (open -e .env 2>/dev/null || xdg-open .env 2>/dev/null || true)
  read -r -n1 -p "Press any key when the key is saved..."
  echo
fi

.venv/bin/python -m reqcheck.server

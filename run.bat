@echo off
setlocal
cd /d "%~dp0"
title ReqCheck

rem --- find Python 3.10+ ---
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (where python >nul 2>nul && set "PY=python")
if not defined PY (
  echo [ReqCheck] Python not found.
  echo            Install Python 3.10+ from https://www.python.org/downloads/
  echo            and tick "Add python.exe to PATH" during install.
  pause
  exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
  echo [ReqCheck] Python 3.10 or newer is required.
  pause
  exit /b 1
)
for /f "delims=" %%v in ('%PY% --version') do echo [ReqCheck] %%v

rem --- virtual environment ---
if not exist ".venv\Scripts\python.exe" (
  echo [ReqCheck] Creating virtual environment...
  %PY% -m venv .venv
  if errorlevel 1 ( echo [ReqCheck] Failed to create .venv & pause & exit /b 1 )
)

rem --- dependencies (full log goes to install_log.txt) ---
echo [ReqCheck] Installing dependencies, please wait (first run 1-3 minutes)...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --upgrade pip > install_log.txt 2>&1
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --prefer-binary -r requirements.txt >> install_log.txt 2>&1
if errorlevel 1 (
  echo.
  echo [ReqCheck] pip install failed. Last lines of install_log.txt:
  echo ------------------------------------------------------------
  powershell -NoProfile -Command "Get-Content -Path 'install_log.txt' -Tail 30"
  echo ------------------------------------------------------------
  echo Send install_log.txt to Claude.
  pause
  exit /b 1
)
echo [ReqCheck] Dependencies OK.

rem --- API key ---
if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo [ReqCheck] Created .env. Paste your key into LLM_API_KEY=, save and close Notepad.
  notepad ".env"
)

rem --- start web UI (browser opens automatically) ---
".venv\Scripts\python.exe" -m reqcheck.server
pause

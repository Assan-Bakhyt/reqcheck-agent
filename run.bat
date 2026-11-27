@echo off
rem ReqCheck: one command for Windows.
rem   run.bat <requirements file> [report file]
rem   run.bat docs\requirements.pdf reports\report.md
rem First run creates .venv, installs dependencies and creates .env (paste your key there).
setlocal
cd /d "%~dp0"

if "%~1"=="" (
  echo Usage: run.bat ^<requirements file^> [report file]
  echo Example: run.bat docs\requirements.pdf reports\report.md
  if not defined REQCHECK_NOPAUSE pause
  exit /b 2
)
set "IN=%~1"
set "OUT=%~2"
if "%OUT%"=="" set "OUT=reports\report.md"

rem --- find Python 3.10+ ---
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (where python >nul 2>nul && set "PY=python")
if not defined PY (
  echo [ReqCheck] Python not found. Install Python 3.10+ from https://www.python.org/downloads/
  echo            and tick "Add python.exe to PATH" during install.
  exit /b 1
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
  echo [ReqCheck] Python 3.10 or newer is required.
  exit /b 1
)

rem --- virtual environment and dependencies (log: install_log.txt) ---
if not exist ".venv\Scripts\python.exe" (
  echo [ReqCheck] Creating virtual environment...
  %PY% -m venv .venv
  if errorlevel 1 ( echo [ReqCheck] Failed to create .venv & exit /b 1 )
)
echo [ReqCheck] Checking dependencies (first run 1-3 minutes)...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q --prefer-binary -r requirements.txt > install_log.txt 2>&1
if errorlevel 1 (
  echo [ReqCheck] pip install failed. Last lines of install_log.txt:
  powershell -NoProfile -Command "Get-Content -Path 'install_log.txt' -Tail 30"
  exit /b 1
)

rem --- API key ---
if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo [ReqCheck] Created .env. Paste your key into LLM_API_KEY=, save and close Notepad.
  notepad ".env"
)

".venv\Scripts\python.exe" -m reqcheck "%IN%" "%OUT%"
exit /b %errorlevel%

@echo off
setlocal
rem Auto-bootstraps .venv on a clean machine (Python 3.10-3.13) and starts Chat Context + optional ngrok tunnel.
cd /d "%~dp0"

if not exist "%SystemRoot%\System32\vcruntime140_1.dll" (
  echo [setup] Installing Microsoft VC++ 2015-2022 Redistributable...
  winget install -e --id Microsoft.VCRedist.2015+.x64 --silent --accept-package-agreements --accept-source-agreements >nul 2>nul
)

if not exist ".venv\Scripts\python.exe" (
  set "PY_CMD="
  for %%V in (3.12 3.13 3.11 3.10) do (
    py -%%V -c "import sys; raise SystemExit(0 if (3,10)<=sys.version_info[:2]<=(3,13) else 1)" >nul 2>nul && (
      set "PY_CMD=py -%%V"
      goto :found_py
    )
  )
  where python >nul 2>nul && (
    python -c "import sys; raise SystemExit(0 if (3,10)<=sys.version_info[:2]<=(3,13) and 'WindowsApps' not in sys.executable else 1)" >nul 2>nul && set "PY_CMD=python"
  )
:found_py
  if not defined PY_CMD (
    echo [setup] Installing Python 3.12 via winget...
    winget install -e --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements
    set "PY_CMD=py -3.12"
  )
  echo [setup] Creating Python virtual environment...
  %PY_CMD% -m venv .venv
  if errorlevel 1 (
    echo [error] Python 3.10-3.13 not available. Install Python 3.12 and retry.
    pause
    exit /b 1
  )
  echo [setup] Installing dependencies from requirements.txt...
  .venv\Scripts\python -m pip install --upgrade pip >nul 2>nul
  .venv\Scripts\pip install -r requirements.txt
  if errorlevel 1 (
    echo [error] Dependency installation failed.
    pause
    exit /b 1
  )
)

set "NGROK_URL="
if exist "data\ngrok_url.txt" (
  set /p NGROK_URL=<"data\ngrok_url.txt"
)

where ngrok >nul 2>nul && (
  tasklist /FI "IMAGENAME eq ngrok.exe" | find /I "ngrok.exe" >nul || (
    if defined NGROK_URL (
      start "ngrok chat-context" /min ngrok http 8767 --url %NGROK_URL%
    ) else (
      start "ngrok chat-context" /min ngrok http 8767
    )
  )
)

if not exist "Chat Context.lnk" (
  if exist ".venv\Scripts\pythonw.exe" (
    ".venv\Scripts\pythonw.exe" -m ctx.self_dev --setup-shortcuts >nul 2>nul
  )
)

if exist "%~dp0start_control_panel.bat" (
  call "%~dp0start_control_panel.bat" %*
) else if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" -m ctx.control_panel %*
) else (
  .venv\Scripts\python.exe -m ctx.control_panel %*
)

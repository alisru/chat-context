@echo off
setlocal
rem Launches the native desktop Chat Context Control Panel (no browser window, no console window).
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [control-panel] .venv not found. Run start_chat_context.bat once to bootstrap dependencies.
  pause
  exit /b 1
)

if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" -m ctx.control_panel %*
) else (
  start "" ".venv\Scripts\python.exe" -m ctx.control_panel %*
)

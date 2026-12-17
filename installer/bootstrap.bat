@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0.."

set "QUIET=0"
set "SKIP_MCP=0"
:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--quiet" set "QUIET=1"
if /i "%~1"=="-q" set "QUIET=1"
if /i "%~1"=="--skip-mcp" set "SKIP_MCP=1"
shift
goto parse_args
:args_done

set "APP_VER=2.9.8"
if exist "VERSION" set /p APP_VER=<VERSION

echo [Chat Context v%APP_VER%] Fast Bootstrap Installer
echo ===============================================

where uv >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo [1/4] Installing uv package manager...
    powershell -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    set "PATH=%USERPROFILE%\.local\bin;%USERPROFILE%\.cargo\bin;%PATH%"
) else (
    echo [1/4] uv already installed.
)

echo [2/4] Creating Python 3.12 virtual environment (.venv)...
uv venv --python 3.12 .venv
if %ERRORLEVEL% NEQ 0 (
    python -m venv .venv
    if %ERRORLEVEL% NEQ 0 (
        echo [ERROR] Failed to create Python virtual environment.
        if "%QUIET%"=="0" pause
        exit /b 1
    )
)

echo [3/4] Installing dependencies...
if exist ".venv\Scripts\python.exe" (
    where uv >nul 2>nul
    if %ERRORLEVEL% EQU 0 (
        uv pip install --python .venv\Scripts\python.exe -r requirements.txt
    ) else (
        .venv\Scripts\python.exe -m pip install -r requirements.txt
    )
) else (
    pip install -r requirements.txt
)
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Dependency installation failed with exit code %ERRORLEVEL%.
    if "%QUIET%"=="0" pause
    exit /b %ERRORLEVEL%
)

if "%SKIP_MCP%"=="0" (
    echo [4/4] Auto-configuring MCP clients (Claude Desktop, Cursor, Windsurf, Codex, Gemini CLI)...
    .venv\Scripts\python.exe -m ctx.setup_mcp --all
    if %ERRORLEVEL% NEQ 0 (
        echo [WARN] MCP client auto-configuration returned exit code %ERRORLEVEL%.
    )
) else (
    echo [4/4] Skipping MCP auto-configuration (--skip-mcp).
)

echo.
echo Setup complete! Launch with start_chat_context.bat or:
echo   .venv\Scripts\python.exe -m ctx.tray
if "%QUIET%"=="0" pause
exit /b 0

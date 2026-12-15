@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title LocalMind Engine

rem --- Find a suitable Python interpreter (3.12 preferred) -----------------
set "PY_CMD="
py -3.12 -c "import sys" >nul 2>nul && set "PY_CMD=py -3.12"
if not defined PY_CMD (
  py -3 -c "import sys" >nul 2>nul && set "PY_CMD=py -3"
)
if not defined PY_CMD (
  python -c "import sys" >nul 2>nul && set "PY_CMD=python"
)
if not defined PY_CMD (
  echo [LocalMind] Python 3.10+ was not found.
  echo             Install Python 3.12 from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
  exit /b 1
)

%PY_CMD% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 (
  echo [LocalMind] Python 3.10 or newer is required.
  exit /b 1
)

rem --- Install dependencies on first run ------------------------------------
%PY_CMD% -c "import fastapi, uvicorn, llama_cpp, huggingface_hub, typer, rich, psutil, dotenv" >nul 2>nul
if errorlevel 1 (
  echo [LocalMind] Dependencies are missing - installing from requirements.txt, first run only...
  %PY_CMD% -m pip install -r requirements.txt
  if errorlevel 1 (
    echo [LocalMind] Installation failed. See README.md - Troubleshooting.
    exit /b 1
  )
)

echo [LocalMind] Starting LocalMind Engine - open http://127.0.0.1:11434 in your browser
%PY_CMD% cli.py serve %*
set "EXITCODE=%ERRORLEVEL%"
if not "%EXITCODE%"=="0" (
  echo.
  echo [LocalMind] The server exited with code %EXITCODE%.
  pause
)
exit /b %EXITCODE%

@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title LocalMind Engine - EXE build

rem Rebuilds LocalMind.exe (single-file Windows app) from this source folder.
rem The finished exe is copied next to this script as LocalMind.exe.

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
  exit /b 1
)

%PY_CMD% -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
  echo [LocalMind] Installing PyInstaller...
  %PY_CMD% -m pip install pyinstaller
  if errorlevel 1 exit /b 1
)

echo [LocalMind] Building LocalMind.exe - this can take a few minutes...
%PY_CMD% -m PyInstaller --noconfirm --clean --onefile --console --name LocalMind ^
  --icon "%~dp0localmind.ico" ^
  --add-data "%~dp0static;static" ^
  --collect-all llama_cpp ^
  --collect-submodules uvicorn --collect-submodules anyio --collect-submodules huggingface_hub ^
  --collect-all hf_xet ^
  --hidden-import httptools --hidden-import websockets --hidden-import watchfiles ^
  --copy-metadata fastapi --copy-metadata uvicorn --copy-metadata huggingface_hub ^
  --copy-metadata pydantic --copy-metadata starlette ^
  --exclude-module torch --exclude-module torchvision --exclude-module torchaudio ^
  --exclude-module transformers --exclude-module cv2 --exclude-module scipy ^
  --exclude-module pandas --exclude-module pyarrow --exclude-module sklearn ^
  --exclude-module onnxruntime --exclude-module av --exclude-module grpc ^
  --exclude-module boto3 --exclude-module botocore --exclude-module matplotlib ^
  --exclude-module lxml --exclude-module datasets --exclude-module tensorflow ^
  --exclude-module psycopg --exclude-module psycopg_binary ^
  --distpath "%~dp0dist_exe" --workpath "%~dp0build_exe" --specpath "%~dp0build_exe" ^
  "%~dp0localmind_app.py"
if errorlevel 1 (
  echo [LocalMind] Build failed - see the messages above.
  pause
  exit /b 1
)

copy /y "%~dp0dist_exe\LocalMind.exe" "%~dp0LocalMind.exe" >nul
if errorlevel 1 (
  echo [LocalMind] Could not copy the exe into place.
  pause
  exit /b 1
)

echo.
echo [LocalMind] Done - LocalMind.exe is ready in:
echo             %~dp0LocalMind.exe
pause
exit /b 0
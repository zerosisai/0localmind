@echo off
setlocal EnableExtensions

rem LocalMind Engine CLI wrapper for Windows:
rem   localmind.cmd serve
rem   localmind.cmd pull Qwen/Qwen2.5-0.5B-Instruct-GGUF:q4_k_m
rem   localmind.cmd list | run <model> | rm <model>

set "PY_CMD="
py -3.12 -c "import sys" >nul 2>nul && set "PY_CMD=py -3.12"
if not defined PY_CMD (
  py -3 -c "import sys" >nul 2>nul && set "PY_CMD=py -3"
)
if not defined PY_CMD (
  python -c "import sys" >nul 2>nul && set "PY_CMD=python"
)
if not defined PY_CMD (
  echo [LocalMind] Python 3.10+ was not found in PATH. 1>&2
  exit /b 1
)

%PY_CMD% "%~dp0cli.py" %*
exit /b %ERRORLEVEL%

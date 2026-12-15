@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title LocalMind Engine Launcher

rem One-click launcher for Windows:
rem   - if the LocalMind server is already running, just opens the Web UI
rem   - otherwise starts the server in a minimised window and opens the Web UI when it is ready

call :health
if not errorlevel 1 (
  echo [LocalMind] Server is already running - opening the Web UI...
  start "" "http://127.0.0.1:11434/"
  exit /b 0
)

echo [LocalMind] Starting the LocalMind server in a minimised window...
start "LocalMind Server" /min cmd /c "call start.bat"

set /a TRIES=0
:wait
call :health
if not errorlevel 1 goto ready
set /a TRIES+=1
if %TRIES% GEQ 60 goto failed
ping -n 2 127.0.0.1 >nul
goto wait

:ready
echo [LocalMind] Server is ready - opening http://127.0.0.1:11434/
start "" "http://127.0.0.1:11434/"
exit /b 0

:failed
echo.
echo [LocalMind] The server did not respond within 60 seconds.
echo             Restore the "LocalMind Server" window from the taskbar to see the log
echo             (the first start may still be installing dependencies).
pause
exit /b 1

:health
curl -s -m 2 -o nul "http://127.0.0.1:11434/health" >nul 2>nul
if not errorlevel 1 exit /b 0
powershell -NoProfile -Command "try { if ((Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:11434/health').StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>nul
exit /b %errorlevel%

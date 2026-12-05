@echo off
setlocal
title Studio  -  http://127.0.0.1:8788
cd /d "%~dp0"

if not exist "dist\index.html" (
  echo [studio] Frontend build not found: dist\index.html
  echo [studio] Build it once with:  cd web ^&^& npm ci ^&^& npm run build
  echo.
  pause
  exit /b 1
)

rem Python: set STUDIO_PYTHON to your interpreter, otherwise PATH python is used
set "PY=%STUDIO_PYTHON%"
if not defined PY set "PY=python"

set "PORT=%STUDIO_PORT%"
if not defined PORT set "PORT=8788"

rem ComfyUI location and output dir are read from env in core.py:
rem   COMFY_DIR, COMFY_URL, STUDIO_LORA_DIR, STUDIO_OUT_DIR, STUDIO_DB

netstat -ano | findstr /R /C:":%PORT% .*LISTENING" >nul 2>&1
if not errorlevel 1 (
  echo [studio] port %PORT% is already in use - a Studio instance is running.
  start "" http://127.0.0.1:%PORT%
  echo [studio] close the old window first if you want a real restart.
  pause >nul
  exit /b 0
)

"%PY%" -m uvicorn app:app --host 127.0.0.1 --port %PORT%
if not errorlevel 1 exit /b 0

:loop
echo.
echo [studio crashed] restarting in 3s ... (close this window to quit)
timeout /t 3 /nobreak >nul
"%PY%" -m uvicorn app:app --host 127.0.0.1 --port %PORT%
if not errorlevel 1 exit /b 0
goto loop

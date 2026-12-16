@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Academic Metasearch
cd /d "%~dp0" || exit /b 1

echo.
echo   ======================================
echo      Academic Metasearch - Starting
echo   ======================================
echo.

if not exist ".env.bat" goto :configured
cmd /c exit 0
call ".env.bat"
if errorlevel 1 (
    echo [ERROR] Failed to load .env.bat.
    exit /b 1
)
:configured
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\stop_server.ps1" -ProjectRoot "%~dp0." -ValidateOnly >nul
if errorlevel 1 exit /b 1

echo   [1/2] Checking if server is running...
rem 端口默认 8000；如被其他软件占用，在 .env.bat 里加一行：set METASEARCH_PORT=8001
set "PORT=8000"
if defined METASEARCH_PORT set "PORT=%METASEARCH_PORT%"
curl -f -s -o nul --max-time 2 http://127.0.0.1:%PORT%/api/health
if not errorlevel 1 (
    echo         Already running. Opening browser...
    goto :open
)

echo   [2/2] Starting server ^(about 5 seconds^)...
start "" /min python "%~dp0run.py"
if errorlevel 1 exit /b 1

set /a tries=0
:wait
ping -n 2 127.0.0.1 >nul
curl -f -s -o nul --max-time 1 http://127.0.0.1:%PORT%/api/health
if not errorlevel 1 goto :open
set /a tries+=1
if %tries% lss 30 goto :wait

echo.
echo   [ERROR] Failed to start.
echo   Open a terminal here and run: python run.py
echo   If port %PORT% is occupied by other software, create .env.bat with:
echo         set METASEARCH_PORT=8001
echo.
pause
exit /b 1

:open
echo.
echo   Server ready. Opening browser...
start "" http://127.0.0.1:%PORT%
echo.
echo   NOTE: closing this window will NOT stop the server.
echo         To stop: run "stop.bat"
echo.
ping -n 4 127.0.0.1 >nul
exit /b 0

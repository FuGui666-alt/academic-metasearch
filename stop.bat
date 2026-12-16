@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Stop Academic Metasearch
cd /d "%~dp0" || exit /b 1
if not exist ".env.bat" goto :configured
cmd /c exit 0
call ".env.bat"
if errorlevel 1 (
    echo [ERROR] Failed to load .env.bat.
    exit /b 1
)
:configured
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\stop_server.ps1" -ProjectRoot "%~dp0."
exit /b %errorlevel%

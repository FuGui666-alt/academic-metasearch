@echo off
title Stop Academic Metasearch
echo.
echo   Stopping Academic Metasearch (ports 8000-8010)...
set "FOUND="
for %%P in (8000 8001 8002 8003 8004 8005 8006 8007 8008 8009 8010) do (
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /R /C:":%%P .*LISTENING"') do (
    powershell.exe -NoProfile -Command "$c = Get-CimInstance Win32_Process -Filter 'ProcessId=%%p'; if ($c.CommandLine -match 'run\.py|学术元搜索\.exe') { Stop-Process -Id %%p -Force -ErrorAction Stop; exit 0 } else { exit 1 }" >nul 2>&1 && set "FOUND=1"
)
)
if defined FOUND (
    echo   Stopped.
) else (
    echo   Not running.
)
echo.
ping -n 3 127.0.0.1 >nul

@echo off
:: Batch script to register and start Animesha Edge Server Windows Service
:: Right-click and choose "Run as administrator"

net session >nul 2>&1
if %errorLevel% neq 0 (
    echo [ERROR] This script requires Administrator privileges.
    echo Please right-click this file and choose 'Run as administrator'.
    pause
    exit /b 1
)

cd /d "C:\Animesha"
echo Registering Animesha Edge Server Service...
call "C:\Animesha\start.cmd" install-service
echo.
echo ========================================================
echo Animesha Service Status:
call "C:\Animesha\start.cmd" service-status
echo ========================================================
pause

@echo off
title Setup IIS SANGAMS2TAPI Site
echo ========================================================
echo Setting up SANGAMS2TAPI site on IIS (Port 8088)...
echo ========================================================

net session >nul 2>&1
if %errorLevel% neq 0 (
    echo [ERROR] This script requires Administrator privileges.
    echo Please right-click this file and choose "Run as administrator".
    pause
    exit /b 1
)

set APPCMD=%windir%\system32\inetsrv\appcmd.exe
if not exist "%APPCMD%" (
    echo [ERROR] IIS is not installed on this system.
    echo %APPCMD% was not found.
    pause
    exit /b 1
)

set SITENAME=SANGAMS2TAPI
set APPPOOL=SANGAMS2TAPI
set PORT=8088
set SITE_PATH=%~dp0Sangam-API

echo 1. Configuring App Pool [%APPPOOL%]...
"%APPCMD%" list apppool "%APPPOOL%" >nul 2>&1
if %errorlevel% neq 0 (
    "%APPCMD%" add apppool /name:"%APPPOOL%" /managedRuntimeVersion:""
) else (
    "%APPCMD%" set apppool "%APPPOOL%" /managedRuntimeVersion:""
)

echo 2. Configuring IIS Site [%SITENAME%] on port %PORT%...
"%APPCMD%" list site "%SITENAME%" >nul 2>&1
if %errorlevel% neq 0 (
    "%APPCMD%" add site /name:"%SITENAME%" /bindings:"http/*:%PORT%:" /physicalPath:"%SITE_PATH%"
) else (
    "%APPCMD%" set site "%SITENAME%" /bindings:"http/*:%PORT%:"
    "%APPCMD%" set site "%SITENAME%" /[path='/'].physicalPath:"%SITE_PATH%"
)

echo 3. Assigning App Pool to Site...
"%APPCMD%" set app "%SITENAME%/" /applicationPool:"%APPPOOL%"

echo 4. Starting App Pool and Site...
"%APPCMD%" start apppool /apppool.name:"%APPPOOL%" >nul 2>&1
"%APPCMD%" start site /site.name:"%SITENAME%" >nul 2>&1

echo.
echo ========================================================
echo IIS Setup Complete!
echo Site URL: http://localhost:%PORT%
echo Test URL: http://localhost:%PORT%/api/animesha/capabilities
echo ========================================================
pause


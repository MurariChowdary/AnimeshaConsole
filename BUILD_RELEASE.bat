@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
powershell.exe -NoProfile -NoLogo -ExecutionPolicy Bypass -File ".\BUILD_DIST.ps1" -Release
set "result=%errorlevel%"
if not "%result%"=="0" echo BUILD FAILED. Do not distribute a new release.
popd
pause
exit /b %result%

@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
"runtime\AnimeshaEdge.exe" --restore
set "status=%errorlevel%"
popd
pause
exit /b %status%

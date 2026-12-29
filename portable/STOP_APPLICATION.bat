@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || goto failed
if not exist "runtime\AnimeshaEdge.exe" goto missing
if not exist "runtime\_internal\python312.dll" goto missing
"runtime\AnimeshaEdge.exe" --stop
if errorlevel 1 goto failed
popd
exit /b 0
:missing
echo Runtime is incomplete. Extract the entire archive first.
:failed
echo Check the error above and logs\startup.log if available.
pause
exit /b 1

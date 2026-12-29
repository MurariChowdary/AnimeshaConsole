@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
"runtime\AnimeshaEdge.exe" --setup-lan
popd
pause

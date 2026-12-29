@echo off
setlocal DisableDelayedExpansion
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Belt.ps1" 
if errorlevel 1 echo Check the error above before continuing.
pause

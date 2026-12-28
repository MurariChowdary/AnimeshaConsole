@echo off
setlocal DisableDelayedExpansion
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0UPDATE_OFFICE_APP.ps1"
if errorlevel 1 echo The update did not finish. Check the message above.
pause

@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || goto failed
if exist "data\config.db" goto mixed
if not exist "runtime\AnimeshaEdge.exe" goto missing
if not exist "runtime\_internal\python312.dll" goto missing
if not exist "postgresql\bin\postgres.exe" goto missing
if not exist "migrations\001_evidence.sql" goto missing
echo Starting Sangam. First-time database setup may take a few minutes.
"runtime\AnimeshaEdge.exe" --launch
if errorlevel 1 goto failed
popd
exit /b 0
:mixed
echo This folder contains an older database. Keep this folder and its data.
echo Extract the complete ZIP into a NEW empty folder, then run Start there.
echo Do not overwrite an earlier installation. Verify your cameras and history.
goto failed
:missing
echo Runtime is incomplete. Extract the entire archive first.
:failed
echo Check the error above and %%LOCALAPPDATA%%\AnimeshaEdge\Sangam\logs.
pause
exit /b 1

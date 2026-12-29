@echo off
setlocal DisableDelayedExpansion
set "browser="
for %%B in ("%ProgramFiles%\Google\Chrome\Application\chrome.exe" "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe") do if not defined browser if exist "%%~B" set "browser=%%~B"
if not defined browser (
  echo Chrome or Edge required.
  pause
  exit /b 1
)
start "" "%browser%" --user-data-dir="%LOCALAPPDATA%\AnimeshaEdge\DeliveriesBrowser" --disable-extensions --no-first-run --no-default-browser-check --disable-sync --app="http://127.0.0.1:8800/#/items?tab=deliveries"

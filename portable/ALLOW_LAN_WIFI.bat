@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
echo Adding Windows Firewall rules for Sangam / Animesha on Private Wi-Fi/LAN (TCP ports 8817, 8818)...
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Start-Process powershell -Verb RunAs -Wait -ArgumentList '-NoProfile -ExecutionPolicy Bypass -Command \"netsh advfirewall firewall delete rule name=''Animesha Edge WiFi Console'' | Out-Null; netsh advfirewall firewall add rule name=''Animesha Edge WiFi Console'' dir=in action=allow protocol=TCP localport=8817,8818 profile=private,domain | Out-Null; Write-Host ''Firewall ports 8817 and 8818 opened on Private/Domain networks.''\"'"
if errorlevel 1 (
    echo Could not elevate permissions. Right-click this file and choose Run as administrator.
) else (
    echo Done. Other laptops on the same Wi-Fi can now open this dashboard using the Wi-Fi IP URL.
)
popd
pause

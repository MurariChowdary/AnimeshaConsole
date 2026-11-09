@echo off
rem start.cmd -- runs start.ps1 without changing the machine's execution policy.
rem Double-click it for the console, or:  start.cmd test   start.cmd store --camera entrance
rem -ExecutionPolicy Bypass applies to this one PowerShell process only.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*

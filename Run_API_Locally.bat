@echo off
title Stock2Track API - Sangam Brothers
cd /d "%~dp0Sangam-API"
echo Starting Stock2Track API on http://localhost:5000 ...
Stock2Track.Api.exe --urls "http://0.0.0.0:5000;http://localhost:5000"
pause


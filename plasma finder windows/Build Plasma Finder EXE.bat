@echo off
title Plasma Sheet Finder - building plasma_sheet_finder.exe
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_plasma_finder.ps1" %*
echo.
pause

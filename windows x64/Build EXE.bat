@echo off
title Sign Maker - building sign_maker.exe
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_exe.ps1" %*
echo.
pause

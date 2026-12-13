@echo off
title Sign Maker
cd /d "%~dp0"
rem Runs sign_maker.py with whichever Python is installed (libraries install themselves).
where py >nul 2>nul && (py -3 sign_maker.py %* & goto end)
where python >nul 2>nul && (python sign_maker.py %* & goto end)
where python3 >nul 2>nul && (python3 sign_maker.py %* & goto end)
echo Python was not found. Double-click "Build EXE.bat" instead - it installs Python
echo for you and makes sign_maker.exe, which needs nothing installed.
:end
echo.
pause

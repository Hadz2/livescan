@echo off
setlocal
cd /d "%~dp0"
title LiveScan setup
echo Setting up LiveScan in this folder only. This takes a few minutes the first time.
set "PY="
py -3.11 -c "pass" >nul 2>&1 && set "PY=py -3.11"
if not defined PY py -3.12 -c "pass" >nul 2>&1 && set "PY=py -3.12"
if not defined PY python -c "import sys; sys.exit(sys.version_info[:2] not in ((3,11),(3,12)))" >nul 2>&1 && set "PY=python"
if not defined PY goto nopython
if not exist ".venv\Scripts\python.exe" %PY% -m venv .venv
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --only-binary=:all: -r requirements.txt
if errorlevel 1 goto failed
echo.
echo Getting the photo matcher, 89 MB, first time only...
".venv\Scripts\python.exe" -m livescan model
echo.
echo Adding a LiveScan icon to your desktop...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0desktop-icon.ps1"
if errorlevel 1 echo The icon could not be added. You can still start LiveScan with run.bat.
echo.
echo Checking with the saved screenshots...
".venv\Scripts\python.exe" -m livescan replay
if errorlevel 1 goto broken
echo.
echo Setup finished. You should see lot 558 won at $6 above. Double-click LiveScan on your desktop to start.
pause
exit /b 0
:nopython
echo.
echo LiveScan needs Python 3.11, 64-bit. To install it for your user only, open Terminal and paste:
echo.
echo     py install 3.11
echo.
echo Then run setup.bat again.
pause
exit /b 1
:failed
echo.
echo Setup did not finish. Check your internet connection and run setup.bat again.
pause
exit /b 1
:broken
echo.
echo The parts installed but the check failed. If the message mentions a DLL, install the
echo Microsoft Visual C++ Redistributable x64 from microsoft.com, then run setup.bat again.
echo Details are in data\logs\livescan.log
pause
exit /b 1

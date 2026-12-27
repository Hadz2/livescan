@echo off
cd /d "%~dp0"
title LiveScan tests
if not exist ".venv\Scripts\python.exe" (
  echo Please double-click setup.bat first.
  pause
  exit /b 1
)
echo Running all tests. This can take a few minutes.
".venv\Scripts\python.exe" -m pytest tests -q
pause

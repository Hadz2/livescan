@echo off
(
  cd /d "%~dp0"
  title LiveScan - keep this window open
  if not exist ".venv\Scripts\python.exe" (
    echo Please double-click setup.bat first.
    pause
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m livescan start
  if errorlevel 1 (
    echo LiveScan stopped because of a problem. Details are in data\logs\livescan.log
    pause
  )
  exit /b
)

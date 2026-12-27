@echo off
cd /d "%~dp0"
title LiveScan PC check
if not exist ".venv\Scripts\python.exe" (
  echo Please double-click setup.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m livescan check > pc-report.txt 2>&1
powershell -NoProfile -Command "Get-CimInstance Win32_Processor | ForEach-Object Name; 'RAM GB: ' + [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory/1GB); Get-CimInstance Win32_VideoController | ForEach-Object Name" >> pc-report.txt 2>&1
echo Timing text reading. This takes about a minute...
".venv\Scripts\python.exe" -m livescan bench >> pc-report.txt 2>&1
type pc-report.txt
echo.
echo Saved as pc-report.txt. It lists your open window titles, so look it over before sharing.
pause

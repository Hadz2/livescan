# Puts a LiveScan shortcut on this user's desktop. Changes nothing else.
$ErrorActionPreference = "Stop"
$link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath("Desktop")) "LiveScan.lnk"))
$link.TargetPath = Join-Path $PSScriptRoot "run.bat"
$link.WorkingDirectory = $PSScriptRoot
$link.IconLocation = (Join-Path $PSScriptRoot "livescan\static\livescan.ico") + ",0"
$link.Description = "Start LiveScan"
$link.Save()

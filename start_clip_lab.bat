@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0clip_lab.ps1" %*
if errorlevel 1 pause

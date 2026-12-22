@echo off
rem Run LiveTrans server automatically at logon (windowless). Run start.bat once first.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0autostart.ps1"
pause

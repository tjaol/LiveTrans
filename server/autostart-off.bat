@echo off
rem Stop running LiveTrans at logon.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0autostart.ps1" -Remove
pause

@echo off
rem Start the LiveTrans local server. First run creates .venv and installs dependencies.
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto run
echo First run: creating virtual environment and installing dependencies...
python -m venv .venv
if errorlevel 1 goto err
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
if errorlevel 1 goto err
:run
".venv\Scripts\python.exe" -m livetrans %*
goto :eof
:err
echo Setup failed. Make sure Python 3.11+ is installed and on PATH.
pause

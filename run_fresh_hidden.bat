@echo off
REM Fresh start: truncate + download/import from 28th + run forever
cd /d "%~dp0"
set KPI_DASHBOARD_PORT=5001

if not exist ".venv\Scripts\python.exe" (
    echo Virtual environment missing. Run:  .\run.ps1
    exit /b 1
)

if not exist "logs" mkdir logs
echo %DATE% %TIME% starting fresh start > logs\pipeline_stderr.log
echo %DATE% %TIME% starting fresh start > logs\pipeline_stdout.log

start "NCE-FreshStart" /MIN cmd /c "cd /d "%~dp0" && set KPI_DASHBOARD_PORT=5001 && .venv\Scripts\python.exe backfill_date_range.py --fresh-start >> logs\pipeline_stdout.log 2>> logs\pipeline_stderr.log"

echo Started fresh start.
echo Dashboard: http://localhost:5001
echo Logs: %~dp0logs\pipeline_stdout.log

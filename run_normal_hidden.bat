@echo off
REM Normal hidden operation (no backfill)
cd /d "%~dp0"
set KPI_DASHBOARD_PORT=5001

if not exist ".venv\Scripts\python.exe" (
    echo Virtual environment missing. Run:  .\run.ps1
    exit /b 1
)

if not exist "logs" mkdir logs

if exist "backend\run.py" (
    start "NCE-Normal" /MIN cmd /c "cd /d "%~dp0" && set KPI_DASHBOARD_PORT=5001 && .venv\Scripts\python.exe backend\run.py >> logs\pipeline_stdout.log 2>> logs\pipeline_stderr.log"
) else (
    start "NCE-Normal" /MIN cmd /c "cd /d "%~dp0" && set KPI_DASHBOARD_PORT=5001 && .venv\Scripts\python.exe app.py >> logs\pipeline_stdout.log 2>> logs\pipeline_stderr.log"
)

echo Started. Dashboard: http://localhost:5001

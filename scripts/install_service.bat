@echo off
REM Install CSV Import System as Windows Service using NSSM
REM Make sure NSSM is installed and in PATH

echo ========================================
echo CSV Import System - Service Installer
echo ========================================
echo.

set SERVICE_NAME=CSVImportSystem
set APP_DIR=%~dp0
set PYTHON_EXE=python.exe
set APP_SCRIPT=service_wrapper.py

echo Service Name: %SERVICE_NAME%
echo Application Directory: %APP_DIR%
echo.

REM Check if NSSM is available
where nssm >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    echo ERROR: NSSM (Non-Sucking Service Manager) is not installed or not in PATH.
    echo Please download NSSM from: https://nssm.cc/download
    echo Extract nssm.exe and add it to your PATH or place it in this directory.
    pause
    exit /b 1
)

echo Installing service...
nssm install %SERVICE_NAME% "%PYTHON_EXE%" "%APP_DIR%%APP_SCRIPT%"

if %ERRORLEVEL% EQU 0 (
    echo.
    echo Service installed successfully!
    echo.
    echo To start the service, run:
    echo   net start %SERVICE_NAME%
    echo.
    echo To stop the service, run:
    echo   net stop %SERVICE_NAME%
    echo.
    echo To uninstall the service, run:
    echo   nssm remove %SERVICE_NAME% confirm
    echo.
) else (
    echo.
    echo ERROR: Failed to install service.
    echo Make sure you are running as Administrator.
    echo.
)

pause

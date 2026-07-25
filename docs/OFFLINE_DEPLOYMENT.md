# Offline Deployment Guide

This project can run on a server with no internet, but all Python wheels must be copied first.

## 1) Prepare package bundle on an internet-enabled machine

Use the same Python major/minor version and architecture as the target server.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
mkdir offline_packages
.\.venv\Scripts\python.exe -m pip download -r requirements.txt -d offline_packages
```

Copy these to the offline server:

- project folder
- `offline_packages` folder

## 2) Install on offline server

```powershell
python -m venv .venv
powershell -ExecutionPolicy Bypass -File .\scripts\install_offline.ps1
```

If `pyodbc` import still fails, install Microsoft ODBC Driver 17/18 for SQL Server on the server.

## 3) Run

```powershell
.\.venv\Scripts\python.exe app.py
```

## 4) Production paths and DB mapping

- TX download folder: `E:\NCE NBI FILES\TX\{date}\{HHMM}\`
- IP download folder: `E:\NCE NBI FILES\IP\{date}\{HHMM}\`
- TX database/schema: `TX_KPI.dbo`
- IP database/schema: `IP_KPI.dbo`
- Intervals: `15`, `30`, `60`

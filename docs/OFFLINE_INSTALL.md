# Offline Install Guide

Use this when the target server has no internet access.

## 1) On an internet-connected Windows machine

Use the same Python major/minor version as the offline server.

```powershell
cd "D:\Projects\NCE DOWNLOADER"
python -m pip install --upgrade pip
python -m pip download --dest ".\offline_pkgs" -r ".\requirements-offline.txt"
```

Copy the `offline_pkgs` folder to the offline server (USB/shared folder).

## 2) On the offline server

```powershell
cd "E:\New\NCE DOWNLOAD"
& ".\.venv\Scripts\Activate.ps1"
python -m pip install --no-index --find-links "E:\offline_pkgs" -r ".\requirements-offline.txt"
```

## 3) Verify

```powershell
python -c "import pyodbc,pandas,flask,paramiko; print('offline deps ok')"
```

## 4) Run app

```powershell
$env:KPI_REMOTE_BASE="/opt/oss/server/var/fileint/pm/pmexport_{date}/"
python app.py
```

## Notes

- `pyodbc` also requires Microsoft ODBC Driver 17 or 18 for SQL Server installed on the server.
- If install fails due to Python version mismatch, re-download packages on a machine with the same Python version as the server.

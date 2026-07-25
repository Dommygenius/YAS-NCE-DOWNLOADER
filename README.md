# NCE DOWNLOADER

KPI download (SFTP) + SQL Server import + dashboard on **port 5001**.

> V3 (`E:\New\Import\V3`, port 5000) is separate — do not mix with this project.

## Quick start

```powershell
cd "E:\New\NCE DOWNLOADER"
.\run.ps1
```

Dashboard: http://localhost:5001

## Hidden / permanent run

```powershell
.\run_normal_hidden.bat          # normal operation
.\run_fresh_hidden.bat           # truncate all + import from 28th + forever
.\stop_nce.ps1                   # stop NCE only
.\status_nce.ps1                 # check status
```

## Layout

```
app.py                 Main pipeline + Flask dashboard
core_download.py       SFTP download engine
backfill_date_range.py Date-range backfill + fresh start
continuous_watch.py    Optional ID watcher
dashboard_template.html Dashboard UI
file_ids.json          KPI ID lists
backend/run.py         Service entrypoint
scripts/               Install + offline wheels helper
offline_packages/      Offline pip wheels (required if no internet)
logs/                  Runtime logs
docs/                  Extra documentation
data/                  Reconciliation helpers
```

## Offline install

See `docs/OFFLINE_INSTALL.md`. Needs `offline_packages/` with `.whl` files.

## Environment

| Variable | Default |
|----------|---------|
| `KPI_DASHBOARD_PORT` | 5001 |
| `KPI_BASE_CS` | `E:\New\NCE NBI FILES\TX` |
| `KPI_BASE_PS` | `E:\New\NCE NBI FILES\IP` |

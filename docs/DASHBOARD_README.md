# Interactive Dashboard Guide

## Overview

The CSV Import System includes the **KPI Import System — Official Monitoring Dashboard**, a real-time interactive web dashboard for live monitoring of the import process.

## Features

### Pipeline Overview (New)
- **Download Status** — Clear view of SFTP download progress: CS/PS counts, errors, date, files organized into hour folders (1300, 1400, etc.), and hourly summary chips
- **Import Status** — Current phase, successful/failed counts, rows inserted, duplicates skipped, and current file being processed
- **Download Errors** — List of failed download filenames for quick troubleshooting
- **Hourly Summary** — Visual chips showing file count per hour folder (e.g., 0800: 66, 0900: 66)

### Real-Time Statistics
- **Files Processed**: Total number of files processed
- **Files Successful**: Number of files imported successfully
- **Files Failed**: Number of files that encountered errors
- **Rows Inserted**: Total rows inserted into database
- **Duplicates Skipped**: Rows skipped because they already exist
- **Constraint Violations**: Rows skipped due to unique constraint violations
- **Tables Created**: Number of tables auto-created
- **Elapsed Time**: Time since current cycle started

### Current Status
- **Phase**: Current processing phase (Scanning, Processing, Waiting, etc.)
- **Current File**: Name of file currently being processed
- **CS Files Found/Processed**: Statistics for CS directory
- **PS Files Found/Processed**: Statistics for PS directory

### Activity Log
- Real-time activity log showing:
  - Timestamp
  - Log level (INFO, WARNING, ERROR)
  - Activity message
- Shows last 100 activities
- Auto-scrolls to show latest activities

## Accessing the Dashboard

1. **Start the application:**
   ```bash
   python app.py
   ```

2. **Open your web browser:**
   Navigate to: `http://localhost:5000`

3. **Dashboard auto-refreshes:**
   - Updates every 2 seconds automatically
   - No need to refresh the page manually

## Dashboard Configuration

You can configure the dashboard in `app.py`:

```python
# Dashboard settings
DASHBOARD_ENABLED = True  # Set to False to disable
DASHBOARD_PORT = 5000     # Change port if needed
DASHBOARD_HOST = "0.0.0.0"  # 0.0.0.0 = accessible from network
```

## Status Indicators

- **Running** (Green): Import cycle is in progress
- **Idle** (Gray): System is waiting for next cycle
- **Error** (Red): An error occurred during processing

## Requirements

The dashboard requires Flask. Install it with:

```bash
pip install -r requirements.txt
```

This will install:
- pandas
- pyodbc
- flask

## Network Access

By default, the dashboard is accessible from:
- **Localhost**: `http://localhost:5000`
- **Network**: `http://<your-ip>:5000` (if firewall allows)

To restrict to localhost only, change:
```python
DASHBOARD_HOST = "127.0.0.1"  # Localhost only
```

## Troubleshooting

### Dashboard not loading
1. Check if Flask is installed: `pip install flask`
2. Check if port 5000 is available
3. Check firewall settings
4. Look for errors in console/logs

### Dashboard shows old data
- Dashboard updates every 2 seconds
- If data seems stale, check if the import process is running
- Check browser console for JavaScript errors

### Port already in use
Change the port in configuration:
```python
DASHBOARD_PORT = 5001  # Use different port
```

Then access at: `http://localhost:5001`

## Features

- ✅ Real-time statistics
- ✅ Live activity log
- ✅ Current file tracking
- ✅ Auto-refresh (2 seconds)
- ✅ Beautiful modern UI
- ✅ Responsive design
- ✅ Color-coded status indicators
- ✅ Detailed metrics

## Security Note

The dashboard is designed for internal monitoring. For production use:
- Consider adding authentication
- Use HTTPS if accessing over network
- Restrict access via firewall rules

# Intelligent Scan System - Gap Detection & Backfill

## Overview

The CSV Import System now includes **intelligent gap detection** that automatically scans the database, compares with source files, and ensures **no files are missed**. The system checks the last imported time and backfills any missing files.

## Key Features

### 1. Database Last Import Check
- Queries tracking table for last successfully imported file
- Extracts end time from filename to determine last imported hour
- Provides visibility into import history

### 2. Source File Scanning
- Scans source directories for all available CSV files
- Extracts time ranges from filenames
- Builds complete inventory of available files

### 3. Gap Detection
- Compares database state with source files
- Identifies missing files automatically
- Detects gaps in import history

### 4. Intelligent Backfill
- Automatically imports missing files
- Handles gaps intelligently
- Ensures complete data coverage

## How It Works

### Step 1: Real-Time Import (Hour-1)
```
Current Time: 09:00
Target: Files containing data for 08:00
→ Imports files ending at 08:00 or starting at 08:00
```

### Step 2: Intelligent Gap Detection
```
1. Check Database:
   - Query tracking table for last imported time
   - Example: Last import was at 07:00

2. Scan Source:
   - Find all available files from 07:00 onwards
   - Compare with tracking table

3. Identify Missing:
   - Files in source but not in database
   - Example: Files for 07:00-08:00 that weren't imported

4. Backfill:
   - Import all missing files
   - Ensure complete coverage
```

## Example Scenarios

### Scenario 1: Normal Operation
```
Database Last Import: 07:00
Current Time: 09:00

Real-Time Import:
- Imports files for 08:00 (hour-1)

Intelligent Scan:
- Checks for files 07:00-09:00
- Finds: All files already imported
- Result: No missing files, database up to date
```

### Scenario 2: Gap Detection
```
Database Last Import: 05:00
Current Time: 09:00

Real-Time Import:
- Imports files for 08:00 (hour-1)

Intelligent Scan:
- Checks for files 05:00-09:00
- Finds: Missing files for 06:00, 07:00
- Result: Automatically imports missing files
- Database now complete from 05:00 to 08:00
```

### Scenario 3: First Run
```
Database Last Import: None
Current Time: 09:00

Real-Time Import:
- Imports files for 08:00 (hour-1)

Intelligent Scan:
- No previous imports found
- Scans last 24 hours (configurable)
- Imports all available files from last 24 hours
- Result: Complete backfill of recent data
```

## Configuration

```python
# Intelligent scan settings
INTELLIGENT_SCAN_ENABLED = True  # Enable/disable intelligent scan
MAX_BACKFILL_HOURS = 24  # Maximum hours to backfill if gaps detected
```

## New Functions

### `get_last_imported_time(database, source_type)`
- Queries tracking table for last imported file
- Extracts end time from filename
- Returns last imported datetime or None

### `get_all_available_files(base_dir, start_date, end_date)`
- Scans source directory for all CSV files
- Extracts time ranges from filenames
- Returns list of (file_path, start_time, end_time)

### `find_missing_files(base_dir, database, source_type)`
- Compares database state with source files
- Identifies files that need to be imported
- Returns list of missing file paths

## Processing Flow

```
1. Start Import Cycle
   ↓
2. Real-Time Import (Hour-1)
   - Get target time window
   - Find files matching hour-1
   - Process files
   ↓
3. Intelligent Scan (if enabled)
   - Get last imported time from DB
   - Scan source for available files
   - Compare DB vs Source
   - Find missing files
   ↓
4. Backfill Missing Files
   - Import all missing files
   - Ensure complete coverage
   ↓
5. Complete
   - Database is up to date
   - No gaps in import history
```

## Logging

The system logs detailed information:

```
================================================================================
Starting import cycle - Real-time + Intelligent Gap Detection
Current time: 2026-01-27 09:15:30
Target time window: Files containing data for 2026-01-27 08:00 (hour-1)
Intelligent scan: ENABLED
Max backfill hours: 24
================================================================================
Target time window: 2026-01-27 07:00 to 2026-01-27 08:00 (files ending at 08:00)
Scanning for files containing hour-1 data (08:00)
Found 585 CSV file(s) in directory
Total files to process: 45
================================================================================
Intelligent scan: Checking for missing files in CS source...
Last import found: 2026-01-27 07:00, scanning from 2026-01-27 08:00
Found 1200 available files in E:\U2020 NBI FILES\CS
Found 0 missing files out of 1200 available files
No missing files found - database is up to date
================================================================================
```

## Benefits

### ✅ Complete Coverage
- No files are missed
- Automatic gap detection
- Complete data history

### ✅ Intelligent Backfill
- Automatically fills gaps
- Handles missed imports
- Ensures data continuity

### ✅ Real-Time + Gap Detection
- Real-time import for current data
- Gap detection for historical data
- Best of both worlds

### ✅ Zero Manual Intervention
- Fully automatic
- Self-healing
- No manual checks needed

## Edge Cases Handled

### 1. First Run
- No previous imports
- Scans last 24 hours
- Imports all available files

### 2. System Downtime
- Detects gap when system restarts
- Automatically backfills missing hours
- Ensures continuity

### 3. Partial Imports
- Detects partially imported hours
- Completes missing files
- Ensures completeness

### 4. Multiple UNIQUEIDs
- Handles all UNIQUEIDs
- Ensures each table is complete
- No table left behind

## Summary

The intelligent scan system ensures:
- ✅ **Database Check**: Always knows last imported time
- ✅ **Source Scan**: Complete inventory of available files
- ✅ **Gap Detection**: Automatically finds missing files
- ✅ **Backfill**: Imports missing files automatically
- ✅ **Complete Coverage**: No files are ever missed
- ✅ **Zero Gaps**: Continuous data history guaranteed

Your database will always be complete and up to date!

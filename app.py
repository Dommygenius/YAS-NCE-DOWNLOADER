"""
CSV KPI Import System for Microsoft SQL Server
Automatically imports CSV files from U2020 NBI directories into SQL Server databases.
Runs continuously, executing every hour.
"""

import os
import re
import glob
import hashlib
import logging
from datetime import datetime, timedelta
import time
import traceback
from pathlib import Path
from threading import Thread, Lock
from collections import deque
import json
from typing import Dict, List, Optional, Tuple

try:
    import pyodbc
    import pandas as pd
    from flask import Flask, render_template_string, jsonify, send_file, make_response
except ModuleNotFoundError as exc:
    missing = getattr(exc, "name", "unknown")
    raise SystemExit(
        "Missing Python dependency: "
        f"{missing}. This server is offline, so install packages from local wheels first.\n"
        "Run: powershell -ExecutionPolicy Bypass -File .\\scripts\\install_offline.ps1"
    ) from exc

from core_download import nce_filename_matches_prefixes

# ============================================================================
# CONFIGURATION
# ============================================================================

# Base directories for CSV files - structure: BASE/TX/YYYYMMDD/HH00/ and BASE/IP/YYYYMMDD/HH00/
# e.g. E:\New\NCE NBI FILES\IP\20260204\1300\*.csv (set KPI_BASE_CS / KPI_BASE_PS env to override)
BASE_DIR_CS = os.environ.get("KPI_BASE_CS", r"E:\New\NCE NBI FILES\TX")
BASE_DIR_PS = os.environ.get("KPI_BASE_PS", r"E:\New\NCE NBI FILES\IP")

# Import date override: when set (e.g. "20260204"), scan this date. Empty = use TODAY (real-time).
# Set KPI_IMPORT_DATE="20260204" to force a specific date. Default "" = real-time (today).
_import_date_env = os.environ.get("KPI_IMPORT_DATE", "")
IMPORT_DATE = _import_date_env.strip() if _import_date_env else None

# SQL Server connection settings
# Set SQL_SERVER, USERNAME, and PASSWORD to use SQL Authentication
# Leave USERNAME and PASSWORD as None/empty to use Windows Authentication
SQL_SERVER = "TIGO"  # SQL Server instance name
USERNAME = "pmuser"  # SQL Server username (None for Windows Auth)
PASSWORD = "Pmuser@123"  # SQL Server password (None for Windows Auth)
SQL_DRIVER = None  # Will auto-detect if None

# Full ODBC template (Driver 17 + server + auth). DATABASE=... is replaced per connection
# (TX_KPI, IP_KPI, TRACKING_DB, etc.). Set env KPI_SQL_CONN_TEMPLATE="" to use SQL_SERVER build instead.
_DEFAULT_SQL_CONN_TEMPLATE = "".join(
    line.strip()
    for line in (
        "DRIVER={ODBC Driver 17 for SQL Server};",
        "SERVER=TIGO;",
        "DATABASE=GSM_KPI;",
        "UID=pmuser;",
        "PWD=Pmuser@123;",
    )
)
_sql_tpl_env = os.environ.get("KPI_SQL_CONN_TEMPLATE")
if _sql_tpl_env is None:
    SQL_CONN_TEMPLATE = _DEFAULT_SQL_CONN_TEMPLATE
else:
    SQL_CONN_TEMPLATE = _sql_tpl_env.strip()

# Database names
DB_CS = "TX_KPI"
DB_PS = "IP_KPI"

# Logging configuration
LOG_DIR = "logs"  # Directory where log files will be stored
LOG_FILE_PREFIX = "csv_import"  # Log files will be: csv_import_YYYYMMDD_HHMMSS.log
LOG_LEVEL = logging.INFO

# Processing settings
BATCH_SIZE = 1000  # Rows to insert per batch for large files
MAX_RETRY_ATTEMPTS = 3  # Maximum retry attempts for failed rows
RETRY_DELAY_SECONDS = 2  # Delay between retry attempts
# Keep schema stable by default (prevents accidental table expansion from malformed headers).
AUTO_SCHEMA_EVOLUTION = os.environ.get("KPI_AUTO_SCHEMA_EVOLUTION", "0").strip().lower() in ("1", "true", "yes", "on")

# Duplicate detection settings
ENABLE_UNIQUE_CONSTRAINT = True  # Create UNIQUE constraint on row_hash (prevents duplicates at DB level)
VERIFY_AFTER_INSERT = True  # Verify inserted rows after each batch

# Dashboard settings
DASHBOARD_ENABLED = True  # Enable/disable web dashboard
try:
    DASHBOARD_PORT = int(os.environ.get("KPI_DASHBOARD_PORT", "5001"))
except ValueError:
    DASHBOARD_PORT = 5001
DASHBOARD_HOST = "0.0.0.0"  # Host (0.0.0.0 = all interfaces)
DASHBOARD_BRAND_LOGO = os.environ.get(
    "KPI_BRAND_LOGO",
    r"C:\Users\dwx1408918\.cursor\projects\d-Import\assets\c__Users_dwx1408918_AppData_Roaming_Cursor_User_workspaceStorage_8b88e40a4ff4d43a39994b7560ec6477_images_image-4d1807d9-3895-45cc-be21-afb4ffd21cc5.png",
)
IMPORT_INTERVALS = tuple(
    v.strip() for v in os.environ.get("KPI_IMPORT_INTERVALS", "5,15,30,60").split(",") if v.strip()
)

# File tracking settings
TRACKING_DB = "CS_KPIS"  # Database to store file tracking table
TRACKING_TABLE = "_file_processing_tracker"  # Table to track processed files

# Intelligent scan settings
INTELLIGENT_SCAN_ENABLED = True  # Enable intelligent gap detection and backfill
MAX_BACKFILL_HOURS = 24  # Maximum hours to backfill if gaps detected
REALTIME_CATCHUP_HOURS = 3  # Process hour-1, hour-2, ... hour-N from today (reduces missed hours)
IMPORT_ALL_AVAILABLE_HOURS = True  # When True: import ALL downloaded files (all hours 00–23) — all available = all imported
SKIP_FILE_IF_SLOT_ALREADY_IMPORTED = False  # Do NOT globally skip by (date, hour); rely on per-file tracking/hash to avoid dropping files from same hour

# Download-Import pipeline: download -> import instantly (zero-gap)
DOWNLOAD_ENABLED = True  # Run download before import
# Safety: when False, never drop "unlisted" KPI tables automatically.
# Set KPI_PURGE_UNLISTED_TABLES=1 only if you explicitly want strict cleanup behavior.
PURGE_UNLISTED_TABLES = os.environ.get("KPI_PURGE_UNLISTED_TABLES", "0").strip().lower() in ("1", "true", "yes", "on")
# Zero-Idle Reactive: sense every 5 min when no files
SENSING_CHECK_MINUTES = 5
# Proactive Issue: create Issue Tracker entry after N consecutive "no files" sense attempts
SENSE_FAIL_THRESHOLD = 3

# Local gap-fill: for today's report date, scan hour folders 00..current report hour; if CS or PS
# lacks pmresult CSVs, add that hour to the download batch (not only the last 3 sensed hours).
try:
    GAPFILL_MIN_CSV_PER_SIDE = max(0, int(os.environ.get("KPI_GAPFILL_MIN_CSV", "1")))
except ValueError:
    GAPFILL_MIN_CSV_PER_SIDE = 1
GAPFILL_LOCAL_TODAY = os.environ.get("KPI_GAPFILL_TODAY", "1").strip().lower() not in ("0", "false", "no", "off")

# Sheet1 pivot logic: aggregate by Object Name per hour (single value per object per hour)
AGGREGATE_BY_OBJECT_PER_HOUR = True  # Sum all rows per (Result, Time, Object_Name) — matches GUI pivot

# ============================================================================
# LOGGING SETUP
# ============================================================================

def setup_logging():
    """
    Setup logging with a new timestamped log file for each run.
    Creates logs directory if it doesn't exist.
    Returns the log file path.
    """
    # Create logs directory if it doesn't exist
    if not os.path.exists(LOG_DIR):
        os.makedirs(LOG_DIR)
        print(f"Created logs directory: {LOG_DIR}")
    
    # Create timestamped log filename
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = os.path.join(LOG_DIR, f"{LOG_FILE_PREFIX}_{timestamp}.log")
    
    # Configure logging
    logging.basicConfig(
        level=LOG_LEVEL,
        format='%(asctime)s - %(levelname)s - %(message)s',
        handlers=[
            logging.FileHandler(log_file, encoding='utf-8', mode='w'),  # 'w' for new file each time
            logging.StreamHandler()
        ],
        force=True  # Override any existing configuration
    )
    
    logger = logging.getLogger(__name__)
    logger.info(f"Logging initialized. Log file: {log_file}")
    return log_file

# Initialize logging
LOG_FILE = setup_logging()
logger = logging.getLogger(__name__)

# ============================================================================
# DASHBOARD STATISTICS TRACKING
# ============================================================================

class ImportStatistics:
    """Thread-safe statistics tracker for dashboard."""
    def __init__(self):
        self.lock = Lock()
        self.download_status = "idle"
        self.download_ok = True
        self.download_cs = {"downloaded": 0, "errors": 0, "hourly": {}}
        self.download_ps = {"downloaded": 0, "errors": 0, "hourly": {}}
        self.download_errors = deque(maxlen=150)  # Structured download errors for unified issue view
        self.download_date = ""
        self.last_download_at = None  # When last download cycle finished (iso)
        self.last_import_at = None    # When last import cycle finished (iso)
        self.next_step = None         # "Import" | "Download"
        self.next_step_at = None      # When next step expected (iso)
        self.sensing_status = None       # "Sensing...", "Files found: N", "No files"
        self.sense_files_found = 0       # File count from last sense (before download)
        self.sense_hours_checked = []    # e.g. ["18","17","16"]
        self.sense_files_by_hour = {}    # e.g. {"18":600,"17":600,"16":600}
        self.last_sense_at = None        # When last sense ran (iso)
        self.consecutive_no_files = 0    # For proactive issue: Server Delay after 3
        self.reset()
        self.activity_log = deque(maxlen=500)  # Keep last 500 activities for full trace
        self.purge_events = deque(maxlen=300)  # (timestamp, count) for tables dropped — last 24h
        self.failed_files = deque(maxlen=100)  # Keep last 100 failed files for debugging
        self.error_summary = {}  # Error type -> count
        self.file_history = deque(maxlen=100)  # Recent file processing history
        self.performance_metrics = deque(maxlen=50)  # Performance data
    
    def reset(self):
        """Reset statistics for new cycle."""
        with self.lock:
            self.status = "Idle"
            self.current_file = None
            self.files_processed = 0
            self.files_successful = 0
            self.files_failed = 0
            self.rows_inserted = 0
            self.rows_skipped_duplicates = 0
            self.rows_skipped_constraints = 0
            self.tables_created = 0
            self.start_time = None
            self.last_update = datetime.now().isoformat()
            self.current_phase = "Waiting"
            self.cs_files_found = 0
            self.ps_files_found = 0
            self.cs_files_processed = 0
            self.ps_files_processed = 0
            self.error_summary = {}
            self.cycle_number = (getattr(self, 'cycle_number', 0) + 1)
            self.files_skipped_already_processed = 0
            self.partial_success_files = 0
    
    def set_download_result(self, result: dict):
        """Store download cycle result for dashboard. Adds structured download errors to unified list."""
        with self.lock:
            self.download_status = result.get("status", "unknown")
            self.download_ok = result.get("ok", False)
            cs = result.get("tx", result.get("cs", {"downloaded": 0, "errors": 0, "hourly": {}, "errors_list": []}))
            ps = result.get("ip", result.get("ps", {"downloaded": 0, "errors": 0, "hourly": {}, "errors_list": []}))
            self.download_cs = cs
            self.download_ps = ps
            self.download_date = result.get("date", "")
            self.download_total_expected = result.get("total_expected")
            self.download_recent_files = result.get("recent_downloads", [])
            # Add download errors to unified list with intelligent categorization
            for err in (cs.get("errors_list") or []) + (ps.get("errors_list") or []):
                if isinstance(err, dict):
                    self.download_errors.append({
                        "timestamp": datetime.now().isoformat(),
                        "file": err.get("file", "Unknown"),
                        "error": err.get("error_msg", "Download failed"),
                        "error_type": err.get("error_type", "Other Error"),
                        "source": f"Download-{err.get('source', 'Unknown')}",
                        "hour": err.get("hour", ""),
                    })
    
    def update_status(self, status, phase=None, file=None):
        """Update current status."""
        with self.lock:
            self.status = status
            self.last_update = datetime.now().isoformat()
            if phase:
                self.current_phase = phase
            if file:
                self.current_file = os.path.basename(file) if file else None
    
    def record_purge(self, count: int):
        """Record tables dropped in System Cleanup purge (for Import Health last 24h)."""
        if count > 0:
            with self.lock:
                self.purge_events.append((datetime.now(), count))

    def add_activity(self, message, level="INFO", source=None):
        """Add activity to log. source: Download|Import-TX|Import-IP|System for traceability."""
        with self.lock:
            self.activity_log.append({
                "timestamp": datetime.now().isoformat(),
                "message": message,
                "level": level,
                "source": source or "System"
            })
    
    def increment_files_processed(self):
        """Increment processed files counter."""
        with self.lock:
            self.files_processed += 1
    
    def increment_files_successful(self):
        """Increment successful files counter."""
        with self.lock:
            self.files_successful += 1
    
    def increment_files_failed(self, file_path=None, error_msg=None, source="Import"):
        """Increment failed files counter and track failure details with source."""
        with self.lock:
            self.files_failed += 1
            if file_path and error_msg:
                error_type = self._categorize_error(error_msg)
                self.failed_files.append({
                    "timestamp": datetime.now().isoformat(),
                    "file": os.path.basename(file_path) if file_path else "Unknown",
                    "file_path": file_path,
                    "error": str(error_msg)[:400],
                    "error_type": error_type,
                    "source": source,
                })
    
    def _categorize_error(self, error_msg):
        """Categorize error message for intelligent issue tracking."""
        error_str = str(error_msg).lower()
        if 'not found' in error_str or 'file not found' in error_str:
            return "File Not Found"
        if 'connection' in error_str or 'refused' in error_str:
            return "Connection Error"
        if 'timeout' in error_str or 'timed out' in error_str:
            return "Timeout"
        if 'constraint' in error_str or 'unique' in error_str:
            return "Constraint Violation"
        if 'partial success' in error_str or 'low success rate' in error_str:
            return "Partial Success"
        if 'column' in error_str or 'table' in error_str or 'schema' in error_str:
            return "Schema Mismatch"
        if 'permission' in error_str or 'access' in error_str:
            return "Permission Error"
        if 'type' in error_str or 'conversion' in error_str:
            return "Data Type Error"
        return "Other Error"
    
    def add_file_history(self, file_name, status, rows_inserted=0, rows_skipped=0, duration=None, table_name=None, database=None):
        """Add file to processing history."""
        with self.lock:
            self.file_history.append({
                "timestamp": datetime.now().isoformat(),
                "file": file_name,
                "file_name": file_name,
                "status": status,
                "rows_inserted": rows_inserted,
                "rows_skipped": rows_skipped,
                "duration": duration,
                "table_name": table_name or "",
                "database": database or ""
            })
    
    def add_performance_metric(self, metric_name, value):
        """Add performance metric."""
        with self.lock:
            self.performance_metrics.append({
                "timestamp": datetime.now().isoformat(),
                "metric": metric_name,
                "value": value
            })
    
    def add_rows_inserted(self, count):
        """Add rows inserted."""
        with self.lock:
            self.rows_inserted += count
    
    def add_rows_skipped_duplicates(self, count):
        """Add rows skipped as duplicates."""
        with self.lock:
            self.rows_skipped_duplicates += count
    
    def add_rows_skipped_constraints(self, count):
        """Add rows skipped due to constraints."""
        with self.lock:
            self.rows_skipped_constraints += count
    
    def increment_tables_created(self):
        """Increment tables created counter."""
        with self.lock:
            self.tables_created += 1
    
    def set_files_found(self, cs_count, ps_count):
        """Set number of files found."""
        with self.lock:
            self.cs_files_found = cs_count
            self.ps_files_found = ps_count
    
    def increment_cs_processed(self):
        """Increment CS files processed."""
        with self.lock:
            self.cs_files_processed += 1
    
    def increment_ps_processed(self):
        """Increment PS files processed."""
        with self.lock:
            self.ps_files_processed += 1
    
    def increment_files_skipped_already_processed(self, count: int = 1):
        """Increment files skipped because (date, hour) slot already imported."""
        with self.lock:
            self.files_skipped_already_processed += count
    
    def start_cycle(self):
        """Start new import cycle."""
        with self.lock:
            self.start_time = datetime.now().isoformat()
            self.status = "Running"
            self.current_phase = "Scanning directories"
    
    def get_stats(self):
        """Get current statistics as dict. error_summary is computed from failed_files + download_errors."""
        with self.lock:
            elapsed = None
            if self.start_time:
                start = datetime.fromisoformat(self.start_time)
                elapsed = str(datetime.now() - start).split('.')[0]  # Remove microseconds
            # Recompute error_summary from live data for accurate counts
            es = {}
            for f in list(self.failed_files) + list(getattr(self, 'download_errors', [])):
                et = f.get("error_type", "Other Error")
                es[et] = es.get(et, 0) + 1
            
            return {
                "status": self.status,
                "current_file": self.current_file,
                "current_phase": self.current_phase,
                "files_processed": self.files_processed,
                "files_successful": self.files_successful,
                "files_failed": self.files_failed,
                "rows_inserted": self.rows_inserted,
                "rows_skipped_duplicates": self.rows_skipped_duplicates,
                "rows_skipped_constraints": self.rows_skipped_constraints,
                "tables_created": self.tables_created,
                "start_time": self.start_time,
                "elapsed_time": elapsed,
                "last_update": self.last_update,
                "cs_files_found": self.cs_files_found,
                "ps_files_found": self.ps_files_found,
                "cs_files_processed": self.cs_files_processed,
                "ps_files_processed": self.ps_files_processed,
                "activity_log": list(self.activity_log),
                "failed_files": list(self.failed_files),
                "error_summary": es,
                "file_history": list(self.file_history),
                "cycle_number": getattr(self, 'cycle_number', 0),
                "files_skipped_already_processed": getattr(self, 'files_skipped_already_processed', 0),
                "partial_success_files": getattr(self, 'partial_success_files', 0),
                "download_status": getattr(self, 'download_status', 'idle'),
                "download_ok": getattr(self, 'download_ok', True),
                "download_cs": getattr(self, 'download_cs', {}),
                "download_ps": getattr(self, 'download_ps', {}),
                "download_date": getattr(self, 'download_date', ''),
                "download_total_expected": getattr(self, 'download_total_expected', None),
                "download_recent_files": list(getattr(self, 'download_recent_files', [])),
                "download_errors": list(getattr(self, 'download_errors', [])),
                "log_file": LOG_FILE,
                "last_download_at": getattr(self, 'last_download_at', None),
                "last_import_at": getattr(self, 'last_import_at', None),
                "next_step": getattr(self, 'next_step', None),
                "next_step_at": getattr(self, 'next_step_at', None),
                "sensing_status": getattr(self, 'sensing_status', None),
                "sense_files_found": getattr(self, 'sense_files_found', 0),
                "sense_hours_checked": getattr(self, 'sense_hours_checked', []),
                "sense_files_by_hour": getattr(self, 'sense_files_by_hour', {}),
                "last_sense_at": getattr(self, 'last_sense_at', None),
            }

# Global statistics instance
stats = ImportStatistics()

# ============================================================================
# FLASK DASHBOARD
# ============================================================================

dashboard_app = Flask(__name__)

# Load dashboard HTML from template file
def load_dashboard_html():
    """Load dashboard HTML template."""
    try:
        base_dir = os.path.dirname(__file__)
        candidate_paths = [
            os.path.join(base_dir, "frontend", "dashboard_template.html"),
            os.path.join(base_dir, "dashboard_template.html"),
        ]
        for template_path in candidate_paths:
            if os.path.exists(template_path):
                with open(template_path, "r", encoding="utf-8") as f:
                    return f.read()
    except Exception as e:
        logger.warning(f"Could not load dashboard template: {e}")
    
    # Return minimal fallback HTML
    return """<!DOCTYPE html>
<html>
<head><title>Dashboard</title></head>
<body><h1>Dashboard template file not found. Please ensure dashboard_template.html exists.</h1></body>
</html>"""

@dashboard_app.route('/')
def dashboard():
    """Serve the dashboard HTML."""
    html = load_dashboard_html()
    response = make_response(render_template_string(html))
    # Force browser to always fetch latest dashboard HTML/CSS/JS (avoid stale UI cache).
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@dashboard_app.route('/brand-logo')
def brand_logo():
    """Serve branded logo for dashboard header."""
    if DASHBOARD_BRAND_LOGO and os.path.isfile(DASHBOARD_BRAND_LOGO):
        return send_file(DASHBOARD_BRAND_LOGO)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="12" fill="#0A3F8E"/>'
        '<path d="M14 20c0-4 3-7 7-7h26c4 0 7 3 7 7v24c0 4-3 7-7 7H21c-4 0-7-3-7-7V20z" fill="#F5D20A"/>'
        '</svg>',
        200,
        {"Content-Type": "image/svg+xml"},
    )

def _extract_id_from_table_name(table_name: str, database: str) -> Optional[str]:
    """
    Extract KPI ID from table name for Strict-ID purge logic.
    CS: host03_pmresult_<ID>; PS: <ID> (numeric only).
    """
    if not table_name:
        return None
    if database == DB_CS:
        m = re.match(r"host03_pmresult_(\d+)", table_name, re.I)
        return m.group(1) if m else None
    if database == DB_PS:
        return table_name if table_name.isdigit() else None
    return None


def purge_unlisted_tables():
    """
    Strict-ID Reactive Pipeline: Drop tables whose IDs are NOT in FILEID_CS or FILEID_PS.
    Runs on startup and at the beginning of every cycle.
    Logs each drop as 'System Cleanup' in the Audit Log.
    """
    try:
        from core_download import _load_file_ids
        fileid_cs, fileid_ps = _load_file_ids()
        allowed_cs = fileid_cs
        allowed_ps = fileid_ps
    except Exception as e:
        logger.warning(f"Could not load file IDs for purge: {e}")
        return

    dropped = []

    def _purge_db(database: str, allowed: set):
        conn = None
        try:
            conn = get_sql_connection(database)
            cursor = conn.cursor()
            cursor.execute("""
                SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_TYPE = 'BASE TABLE' AND TABLE_NAME NOT LIKE '[_]%'
                ORDER BY TABLE_NAME
            """)
            tables = [row[0] for row in cursor.fetchall()]
            for tbl in tables:
                tid = _extract_id_from_table_name(tbl, database)
                if tid is None:
                    continue
                if tid not in allowed:
                    try:
                        cursor.execute(f"DROP TABLE [{tbl}]")
                        conn.commit()
                        dropped.append((database, tbl, tid))
                        logger.info(f"System Cleanup: Dropped unlisted table [{database}].[{tbl}] (ID {tid})")
                        stats.add_activity(f"Dropped unlisted table [{tbl}] (ID {tid})", "INFO", "System Cleanup")
                    except Exception as ex:
                        logger.warning(f"Could not drop [{tbl}]: {ex}")
            cursor.close()
        except Exception as e:
            logger.warning(f"Purge error for {database}: {e}")
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    _purge_db(DB_CS, allowed_cs)
    _purge_db(DB_PS, allowed_ps)

    if dropped:
        stats.record_purge(len(dropped))
        stats.add_activity(f"System Cleanup: Removed {len(dropped)} unlisted table(s)", "INFO", "System Cleanup")
        logger.info(f"System Cleanup: Purged {len(dropped)} unlisted tables: {[t[1] for t in dropped]}")


def truncate_all_kpi_data(clear_tracking: bool = True) -> dict:
    """
    Fresh start: remove all rows from every KPI table in TX_KPI and IP_KPI,
    and from the file tracking table in CS_KPIS. Tables are kept; data is cleared.
    """
    summary = {"tx_tables": 0, "ip_tables": 0, "tracking_tables": 0, "errors": []}

    def _clear_database(database: str, count_key: str) -> None:
        conn = None
        try:
            conn = get_sql_connection(database)
            cursor = conn.cursor()
            cursor.execute("""
                SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES
                WHERE TABLE_TYPE = 'BASE TABLE'
                ORDER BY TABLE_NAME
            """)
            tables = [row[0] for row in cursor.fetchall()]
            for tbl in tables:
                try:
                    cursor.execute(f"TRUNCATE TABLE [{tbl}]")
                    conn.commit()
                    summary[count_key] += 1
                    logger.info(f"Fresh start: truncated [{database}].[{tbl}]")
                except Exception:
                    try:
                        cursor.execute(f"DELETE FROM [{tbl}]")
                        conn.commit()
                        summary[count_key] += 1
                        logger.info(f"Fresh start: deleted all rows from [{database}].[{tbl}]")
                    except Exception as ex2:
                        summary["errors"].append(f"{database}.{tbl}: {ex2}")
            cursor.close()
        except Exception as e:
            summary["errors"].append(f"{database}: {e}")
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    _clear_database(DB_CS, "tx_tables")
    _clear_database(DB_PS, "ip_tables")
    if clear_tracking:
        _clear_database(TRACKING_DB, "tracking_tables")

    stats.add_activity(
        f"Fresh start: cleared TX={summary['tx_tables']} IP={summary['ip_tables']} "
        f"tracking={summary['tracking_tables']} table(s)",
        "INFO",
        "System",
    )
    logger.info(
        "Fresh start truncate complete: TX=%s IP=%s tracking=%s errors=%s",
        summary["tx_tables"],
        summary["ip_tables"],
        summary["tracking_tables"],
        len(summary["errors"]),
    )
    return summary


def get_database_statistics():
    """
    Get comprehensive database statistics including table counts, row counts, etc.
    Returns statistics for both CS_KPIS and PS_KPIS databases.
    """
    db_stats = {
        'cs_kpis': {'tables': 0, 'total_rows': 0, 'table_details': []},
        'ps_kpis': {'tables': 0, 'total_rows': 0, 'table_details': []}
    }
    
    try:
        # Get CS_KPIS statistics
        try:
            cs_conn = get_sql_connection(DB_CS)
            cs_cursor = cs_conn.cursor()
            
            # Get all tables (excluding system tables and tracking table)
            cs_cursor.execute("""
                SELECT TABLE_NAME 
                FROM INFORMATION_SCHEMA.TABLES 
                WHERE TABLE_TYPE = 'BASE TABLE' 
                AND TABLE_NAME NOT LIKE '[_]%'
                ORDER BY TABLE_NAME
            """)
            cs_tables = [row[0] for row in cs_cursor.fetchall()]
            db_stats['cs_kpis']['tables'] = len(cs_tables)
            
            # Get row counts for each table
            for table_name in cs_tables:
                try:
                    cs_cursor.execute(f"SELECT COUNT(*) FROM [{table_name}]")
                    row_count = cs_cursor.fetchone()[0]
                    db_stats['cs_kpis']['total_rows'] += row_count
                    db_stats['cs_kpis']['table_details'].append({
                        'name': table_name,
                        'rows': row_count
                    })
                except:
                    pass
            
            cs_cursor.close()
            cs_conn.close()
        except Exception as e:
            logger.debug(f"Error getting CS_KPIS stats: {e}")
        
        # Get PS_KPIS statistics
        try:
            ps_conn = get_sql_connection(DB_PS)
            ps_cursor = ps_conn.cursor()
            
            # Get all tables
            ps_cursor.execute("""
                SELECT TABLE_NAME 
                FROM INFORMATION_SCHEMA.TABLES 
                WHERE TABLE_TYPE = 'BASE TABLE' 
                AND TABLE_NAME NOT LIKE '[_]%'
                ORDER BY TABLE_NAME
            """)
            ps_tables = [row[0] for row in ps_cursor.fetchall()]
            db_stats['ps_kpis']['tables'] = len(ps_tables)
            
            # Get row counts for each table
            for table_name in ps_tables:
                try:
                    ps_cursor.execute(f"SELECT COUNT(*) FROM [{table_name}]")
                    row_count = ps_cursor.fetchone()[0]
                    db_stats['ps_kpis']['total_rows'] += row_count
                    db_stats['ps_kpis']['table_details'].append({
                        'name': table_name,
                        'rows': row_count
                    })
                except:
                    pass
            
            ps_cursor.close()
            ps_conn.close()
        except Exception as e:
            logger.debug(f"Error getting PS_KPIS stats: {e}")
        
    except Exception as e:
        logger.debug(f"Error getting database statistics: {e}")
    
    return db_stats


@dashboard_app.route('/api/stats')
def api_stats():
    """API endpoint for statistics."""
    stats_data = stats.get_stats()
    
    # Add file tracking information
    try:
        ensure_tracking_table()
        connection = get_sql_connection(TRACKING_DB)
        cursor = connection.cursor()
        
        # Get recent processed files (with rows_skipped if available)
        try:
            q = f"""SELECT TOP 100 file_name, table_name, [database], rows_inserted, rows_skipped,
                     status, processed_at, error_message FROM [{TRACKING_TABLE}] ORDER BY processed_at DESC"""
            cursor.execute(q)
            rows = cursor.fetchall()
            has_skipped = True
        except Exception:
            q = f"""SELECT TOP 100 file_name, table_name, [database], rows_inserted,
                     status, processed_at, error_message FROM [{TRACKING_TABLE}] ORDER BY processed_at DESC"""
            cursor.execute(q)
            rows = cursor.fetchall()
            has_skipped = False
        processed_files = []
        for r in rows:
            if has_skipped and len(r) >= 8:
                processed_files.append({
                    'file_name': r[0], 'table_name': r[1], 'database': r[2], 'rows_inserted': r[3],
                    'rows_skipped': r[4] or 0, 'status': r[5],
                    'processed_at': r[6].isoformat() if r[6] else None, 'error_message': r[7],
                })
            else:
                processed_files.append({
                    'file_name': r[0], 'table_name': r[1], 'database': r[2], 'rows_inserted': r[3],
                    'rows_skipped': 0, 'status': r[4],
                    'processed_at': r[5].isoformat() if r[5] else None, 'error_message': r[6] if len(r) > 6 else None,
                })
        
        # Get summary stats
        summary_query = f"""
            SELECT 
                COUNT(*) as total_files,
                SUM(CASE WHEN status = 'Success' THEN 1 ELSE 0 END) as successful_files,
                SUM(CASE WHEN status = 'Failed' THEN 1 ELSE 0 END) as failed_files,
                SUM(rows_inserted) as total_rows_inserted
            FROM [{TRACKING_TABLE}]
        """
        cursor.execute(summary_query)
        summary_row = cursor.fetchone()
        
        last_db = processed_files[0]['processed_at'] if processed_files else None
        # Last imported slot = latest data hour in DB (max end time among successful files)
        last_slot_str = None
        last_slot_dt = None
        for pf in processed_files:
            if pf.get('status') != 'Success':
                continue
            tr = extract_time_range(pf.get('file_name', '') or '')
            if tr:
                _, end = tr
                if last_slot_dt is None or end > last_slot_dt:
                    last_slot_dt = end
        if last_slot_dt:
            last_slot_str = last_slot_dt.strftime('%Y-%m-%d %H:00')
        stats_data['file_tracking'] = {
            'recent_files': processed_files,
            'total_tracked': summary_row[0] if summary_row else 0,
            'tracked_successful': summary_row[1] if summary_row else 0,
            'tracked_failed': summary_row[2] if summary_row else 0,
            'total_rows_tracked': summary_row[3] if summary_row else 0,
            'last_db_import_time': last_db,
            'last_imported_slot': last_slot_str
        }
        
        cursor.close()
        connection.close()
    except Exception as e:
        logger.debug(f"Error getting tracking stats: {e}")
        stats_data['file_tracking'] = {
            'recent_files': [],
            'total_tracked': 0,
            'tracked_successful': 0,
            'tracked_failed': 0,
            'total_rows_tracked': 0,
            'last_db_import_time': None,
            'last_imported_slot': None
        }
    
    # Add database statistics
    try:
        db_stats = get_database_statistics()
        stats_data['database_statistics'] = db_stats
    except Exception as e:
        logger.debug(f"Error getting database statistics: {e}")
        stats_data['database_statistics'] = {
            'cs_kpis': {'tables': 0, 'total_rows': 0, 'table_details': []},
            'ps_kpis': {'tables': 0, 'total_rows': 0, 'table_details': []}
        }
    
    # Add import health metrics
    try:
        ensure_tracking_table()
        connection = get_sql_connection(TRACKING_DB)
        cursor = connection.cursor()
        
        # Get import health metrics (last 24 hours)
        health_query = f"""
            SELECT 
                COUNT(*) as total_files,
                SUM(CASE WHEN status = 'Success' THEN 1 ELSE 0 END) as successful,
                SUM(CASE WHEN status = 'Partial' THEN 1 ELSE 0 END) as partial,
                SUM(CASE WHEN status = 'Failed' THEN 1 ELSE 0 END) as failed,
                SUM(rows_inserted) as total_rows,
                AVG(CAST(rows_inserted AS FLOAT) / NULLIF(rows_inserted + rows_skipped, 0) * 100) as avg_success_rate
            FROM [{TRACKING_TABLE}]
            WHERE processed_at >= DATEADD(hour, -24, GETDATE())
        """
        cursor.execute(health_query)
        health_row = cursor.fetchone()
        
        tables_dropped_24h = 0
        cutoff = datetime.now() - timedelta(hours=24)
        for ts, cnt in getattr(stats, 'purge_events', []):
            if ts >= cutoff:
                tables_dropped_24h += cnt
        stats_data['import_health'] = {
            'last_24h_files': health_row[0] if health_row else 0,
            'last_24h_successful': health_row[1] if health_row else 0,
            'last_24h_partial': health_row[2] if health_row else 0,
            'last_24h_failed': health_row[3] if health_row else 0,
            'last_24h_rows': health_row[4] if health_row else 0,
            'avg_success_rate': round(health_row[5] if health_row and health_row[5] else 100, 2),
            'last_24h_tables_dropped': tables_dropped_24h
        }
        
        cursor.close()
        connection.close()
    except Exception as e:
        logger.debug(f"Error getting import health: {e}")
        stats_data['import_health'] = {
            'last_24h_files': 0,
            'last_24h_successful': 0,
            'last_24h_partial': 0,
            'last_24h_failed': 0,
            'last_24h_rows': 0,
            'avg_success_rate': 100,
            'last_24h_tables_dropped': 0
        }
    
    return jsonify(stats_data)


@dashboard_app.route('/api/reconciliation')
def api_reconciliation():
    """Reconciliation summary: Original vs Automated Import (Incoming Answer Rate, missing slots, etc.)."""
    import importlib.util
    mod_path = Path(__file__).resolve().parent / "data" / "compare_original_vs_automated.py"
    try:
        spec = importlib.util.spec_from_file_location("compare_module", mod_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        summary = mod.get_reconciliation_summary()
        return jsonify(summary)
    except Exception as e:
        logger.debug(f"Reconciliation API error: {e}")
        return jsonify({"ok": False, "error": str(e)}), 500


def start_dashboard():
    """Start Flask dashboard server in separate thread."""
    if DASHBOARD_ENABLED:
        try:
            dashboard_app.run(host=DASHBOARD_HOST, port=DASHBOARD_PORT, debug=False, use_reloader=False, threaded=True)
        except Exception as e:
            logger.error(f"Failed to start dashboard: {e}")



# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

def get_today_path(base_dir: str) -> str:
    """
    Generate date-based directory path for import.
    Uses IMPORT_DATE when set (e.g. 20260204), else today.
    Format: BASE_DIR/YYYYMMDD  -> e.g. E:\\New\\U2020 NBI FILES\\PS\\20260204
    """
    date_str = IMPORT_DATE if IMPORT_DATE else datetime.now().strftime("%Y%m%d")
    return os.path.join(base_dir, date_str)


def extract_uniqueid(filename: str) -> str:
    """
    Extract KPI UNIQUEID from supported filename formats:
    - ..._pmresult_<UNIQUEID>_<interval>_...
    - PM_IG<UNIQUEID>_<interval>_<timestamp>[Z]_01.csv
    """
    try:
        # Remove extension
        name = os.path.splitext(os.path.basename(filename))[0]
        parts = name.split('_')
        for i, p in enumerate(parts):
            if p.lower() == "pmresult" and i + 1 < len(parts):
                return parts[i + 1]
        m = re.match(r"^PM_IG(\d+)_\d+_", name, re.I)
        if m:
            return m.group(1)
        return None
    except Exception as e:
        logger.error(f"Error extracting UNIQUEID from {filename}: {e}")
        return None


def extract_time_range(filename: str) -> Optional[Tuple[datetime, datetime]]:
    """
    Extract time range from supported filename formats.
    For PM_IG files (single timestamp), returns a synthetic (start,end):
    start = timestamp - interval_minutes, end = timestamp.
    """
    try:
        # Remove extension
        name = os.path.splitext(os.path.basename(filename))[0]
        parts = name.split('_')
        for i, p in enumerate(parts):
            if p.lower() == "pmresult" and i + 4 < len(parts):
                start_str = parts[i + 3]
                end_str = parts[i + 4]
                if len(start_str) == 12 and len(end_str) == 12 and start_str.isdigit() and end_str.isdigit():
                    start_time = datetime.strptime(start_str, "%Y%m%d%H%M")
                    end_time = datetime.strptime(end_str, "%Y%m%d%H%M")
                    return (start_time, end_time)
        m = re.match(r"^PM_IG\d+_(\d+)_(\d{12})Z?_", name, re.I)
        if m:
            step = int(m.group(1))
            end_time = datetime.strptime(m.group(2), "%Y%m%d%H%M")
            start_time = end_time - timedelta(minutes=step)
            return (start_time, end_time)
        return None
    except Exception as e:
        logger.debug(f"Error extracting time range from {filename}: {e}")
        return None


def _iter_interval_csv_patterns(date_dir: str) -> List[str]:
    """Build glob patterns for configured KPI intervals in flat + hour folders."""
    patterns: List[str] = []
    for interval in IMPORT_INTERVALS:
        patterns.append(os.path.join(date_dir, f"*_pmresult_*_{interval}_*.csv"))
        patterns.append(os.path.join(date_dir, "*", f"*_pmresult_*_{interval}_*.csv"))
        patterns.append(os.path.join(date_dir, f"PM_IG*_{interval}_*Z_01.csv"))
        patterns.append(os.path.join(date_dir, "*", f"PM_IG*_{interval}_*Z_01.csv"))
        patterns.append(os.path.join(date_dir, f"PM_IG*_{interval}_*_01.csv"))
        patterns.append(os.path.join(date_dir, "*", f"PM_IG*_{interval}_*_01.csv"))
        patterns.append(os.path.join(date_dir, f"HOST03_pmresult_*_{interval}_*.csv"))
        patterns.append(os.path.join(date_dir, "*", f"HOST03_pmresult_*_{interval}_*.csv"))
    return patterns


def _import_side_label(source_type: Optional[str]) -> Optional[str]:
    """Map legacy CS/PS or TX/IP scan labels to downloader prefix side."""
    if not source_type:
        return None
    if source_type in ("CS", "TX"):
        return "TX"
    if source_type in ("PS", "IP"):
        return "IP"
    return source_type


def _source_type_from_base_dir(base_dir: str) -> Optional[str]:
    """Infer TX vs IP from configured import roots."""
    try:
        if os.path.normcase(os.path.abspath(base_dir)) == os.path.normcase(os.path.abspath(BASE_DIR_CS)):
            return "TX"
        if os.path.normcase(os.path.abspath(base_dir)) == os.path.normcase(os.path.abspath(BASE_DIR_PS)):
            return "IP"
    except OSError:
        pass
    return None


def _list_interval_csv_files(date_dir: str, source_type: Optional[str] = None) -> List[str]:
    """List CSV files for all configured intervals under one date directory."""
    files: List[str] = []
    for pattern in _iter_interval_csv_patterns(date_dir):
        files.extend(glob.glob(pattern))
    files = list(set(files))
    label = _import_side_label(source_type)
    if label:
        files = [f for f in files if nce_filename_matches_prefixes(f, label)]
    return files


def get_last_imported_time(database: str, source_type: str) -> Optional[datetime]:
    """
    Get the last imported time from tracking table for a specific database/source.
    Checks the most recent successfully processed file's end time.
    
    Args:
        database: Database name (CS_KPIS or PS_KPIS)
        source_type: 'CS' or 'PS'
    
    Returns:
        Last imported end time as datetime, or None if no imports found
    """
    connection = None
    try:
        connection = get_sql_connection(TRACKING_DB)
        cursor = connection.cursor()
        
        # Get the most recent successfully processed file for this database
        query = f"""
            SELECT TOP 1 file_name, processed_at
            FROM [{TRACKING_TABLE}]
            WHERE [database] = ? AND status = 'Success'
            ORDER BY processed_at DESC
        """
        cursor.execute(query, database)
        row = cursor.fetchone()
        cursor.close()
        
        if row:
            file_name = row[0]
            processed_at = row[1]
            
            # Extract end time from filename
            time_range = extract_time_range(file_name)
            if time_range:
                _, end_time = time_range
                logger.info(f"Last imported time for {source_type} ({database}): {end_time.strftime('%Y-%m-%d %H:00')}")
                return end_time
            
            # Fallback to processed_at if can't extract from filename
            logger.info(f"Last processed time for {source_type} ({database}): {processed_at}")
            return processed_at
        
        logger.info(f"No previous imports found for {source_type} ({database})")
        return None
        
    except Exception as e:
        logger.warning(f"Error getting last imported time for {database}: {e}")
        return None
    finally:
        if connection:
            connection.close()


def get_all_available_files(base_dir: str, start_date: datetime = None, end_date: datetime = None) -> List[Tuple[str, datetime, datetime]]:
    """
    Scan source directory for all available CSV files and extract their time ranges.
    
    Args:
        base_dir: Base directory (CS or PS)
        start_date: Optional start date filter
        end_date: Optional end date filter
    
    Returns:
        List of tuples: (file_path, start_time, end_time)
    """
    available_files = []
    side = _source_type_from_base_dir(base_dir)

    try:
        # If no date range specified, scan today and yesterday
        if start_date is None:
            start_date = datetime.now() - timedelta(days=1)
            start_date = start_date.replace(hour=0, minute=0, second=0, microsecond=0)
        
        if end_date is None:
            end_date = datetime.now()
            end_date = end_date.replace(hour=23, minute=59, second=59, microsecond=999999)
        
        # Scan date range
        current_date = start_date.date()
        end_date_only = end_date.date()
        
        while current_date <= end_date_only:
            date_dir = os.path.join(base_dir, current_date.strftime("%Y%m%d"))
            
            if os.path.exists(date_dir):
                csv_files = _list_interval_csv_files(date_dir, side)
                
                for csv_file in csv_files:
                    time_range = extract_time_range(csv_file)
                    if time_range:
                        file_start, file_end = time_range
                        # Only include if file's time range overlaps with our date range
                        if file_start <= end_date and file_end >= start_date:
                            available_files.append((csv_file, file_start, file_end))
            
            current_date += timedelta(days=1)
        
        # Sort by end time
        available_files.sort(key=lambda x: x[2])
        
        logger.info(f"Found {len(available_files)} available files in {base_dir}")
        return available_files
        
    except Exception as e:
        logger.error(f"Error scanning available files in {base_dir}: {e}")
        return []


def get_scan_range(database: str, source_type: str) -> Tuple[datetime, datetime]:
    """Scan range (start, end) for intelligent scan / missing-slots backfill."""
    if IMPORT_DATE:
        # Scan the full target date (e.g. 20260204 00:00 - 23:59)
        dt = datetime.strptime(IMPORT_DATE, "%Y%m%d")
        scan_start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        scan_end = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        return (scan_start, scan_end)
    last_imported = get_last_imported_time(database, source_type)
    if last_imported:
        scan_start = last_imported.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    else:
        scan_start = datetime.now() - timedelta(hours=MAX_BACKFILL_HOURS)
        scan_start = scan_start.replace(minute=0, second=0, microsecond=0)
    scan_end = datetime.now()
    return (scan_start, scan_end)


def find_missing_files(base_dir: str, database: str, source_type: str) -> List[str]:
    """
    Intelligently scan source directory and compare with database to find missing files.
    
    Args:
        base_dir: Base directory (CS or PS)
        database: Target database name
        source_type: 'CS' or 'PS'
    
    Returns:
        List of file paths that need to be imported
    """
    missing_files = []
    
    try:
        scan_start, scan_end = get_scan_range(database, source_type)
        last_imported = get_last_imported_time(database, source_type)
        if last_imported:
            logger.info(f"Last import found: {last_imported.strftime('%Y-%m-%d %H:00')}, scanning from {scan_start.strftime('%Y-%m-%d %H:00')}")
        else:
            logger.info(f"No previous imports found, scanning last {MAX_BACKFILL_HOURS} hours from {scan_start.strftime('%Y-%m-%d %H:00')}")
        
        available_files = get_all_available_files(base_dir, scan_start, scan_end)
        
        if not available_files:
            logger.info(f"No available files found in source directory")
            return []
        
        # Check which files are missing (not in tracking table)
        for file_path, file_start, file_end in available_files:
            file_hash = get_file_hash(file_path)
            is_processed, _ = is_file_processed(file_path, file_hash)
            
            if not is_processed:
                missing_files.append(file_path)
        
        logger.info(f"Found {len(missing_files)} missing files out of {len(available_files)} available files")
        
        return missing_files
        
    except Exception as e:
        logger.error(f"Error finding missing files: {e}\n{traceback.format_exc()}")
        return []


def get_imported_slots(database: str) -> set:
    """
    Return set of (date, hour) slots already successfully imported for this database.
    Uses file_name from tracker + extract_time_range; slot = (end.date(), end.hour).
    """
    out = set()
    connection = None
    try:
        connection = get_sql_connection(TRACKING_DB)
        cursor = connection.cursor()
        cursor.execute(f"SELECT file_name FROM [{TRACKING_TABLE}] WHERE [database] = ? AND status = 'Success'", database)
        for (fname,) in cursor.fetchall():
            if not fname:
                continue
            tr = extract_time_range(fname)
            if tr:
                _, end = tr
                out.add((end.date(), end.hour))
        cursor.close()
    except Exception as e:
        logger.warning(f"Error getting imported slots for {database}: {e}")
    finally:
        if connection:
            connection.close()
    return out


def find_missing_slots(database: str, start_dt: datetime, end_dt: datetime) -> List[Tuple]:
    """
    Expected hourly slots from start_dt to end_dt, minus already imported.
    Returns list of (date, hour) to backfill.
    """
    imported = get_imported_slots(database)
    expected = []
    cur = start_dt.replace(minute=0, second=0, microsecond=0)
    end = end_dt.replace(minute=0, second=0, microsecond=0)
    while cur <= end:
        expected.append((cur.date(), cur.hour))
        cur += timedelta(hours=1)
    missing = [x for x in expected if x not in imported]
    return missing


def get_target_time_window(hour_offset: int = 1) -> Tuple[datetime, datetime]:
    """
    Get the target time window for real-time import.
    hour_offset=1 -> hour-1 (previous hour), 2 -> hour-2, etc.
    Returns (target_start, target_end); target_end is the hour we want data for.
    """
    now = datetime.now()
    base = now.replace(minute=0, second=0, microsecond=0)
    target_end = base - timedelta(hours=hour_offset)
    target_start = target_end - timedelta(hours=1)
    return (target_start, target_end)


def matches_time_window(filename: str, target_start: datetime, target_end: datetime) -> bool:
    """
    Check if file's time range contains data for the target hour (hour-1).
    Imports all files that have data for the previous hour.
    
    Args:
        filename: CSV filename
        target_start: Target start time (hour-2)
        target_end: Target end time (hour-1)
    
    Returns:
        True if file contains data for target_end hour (hour-1)
        - Files ending at hour-1 (contains data up to hour-1)
        - Files starting at hour-1 (contains data from hour-1)
    """
    time_range = extract_time_range(filename)
    if time_range is None:
        return False
    
    file_start, file_end = time_range
    
    # Match if file contains data for target_end hour (hour-1)
    # File contains data for hour-1 if:
    # 1. File ends at hour-1 (file_end hour == target_end hour)
    # 2. File starts at hour-1 (file_start hour == target_end hour)
    # Both must be on the same date
    same_date = (file_start.date() == target_end.date() and 
                 file_end.date() == target_end.date())
    
    if not same_date:
        return False
    
    # File ends at hour-1 OR file starts at hour-1
    ends_at_target = (file_end.hour == target_end.hour and file_end.minute == 0)
    starts_at_target = (file_start.hour == target_end.hour and file_start.minute == 0)
    
    return ends_at_target or starts_at_target


def slot_from_file_path(path: str) -> Optional[Tuple]:
    """(date, hour) for slot covered by file (using end time), or None."""
    tr = extract_time_range(path)
    if not tr:
        return None
    _, end = tr
    return (end.date(), end.hour)


def file_covers_slot(file_end: datetime, slot_date, slot_hour: int) -> bool:
    """True if file end time matches (slot_date, slot_hour)."""
    return file_end.date() == slot_date and file_end.hour == slot_hour


def should_skip_file_by_slot(path: str, database: str, imported_slots: Optional[set] = None) -> bool:
    """True if SKIP_FILE_IF_SLOT_ALREADY_IMPORTED and (date, hour) already imported."""
    if not SKIP_FILE_IF_SLOT_ALREADY_IMPORTED:
        return False
    slot = slot_from_file_path(path)
    if not slot:
        return False
    slots = imported_slots if imported_slots is not None else get_imported_slots(database)
    return slot in slots


def detect_odbc_driver():
    """
    Automatically detect available ODBC Driver for SQL Server.
    Returns the first available driver found.
    """
    drivers = [
        "ODBC Driver 18 for SQL Server",
        "ODBC Driver 17 for SQL Server",
        "ODBC Driver 13 for SQL Server",
        "SQL Server Native Client 11.0",
        "SQL Server"
    ]
    
    available_drivers = [d for d in pyodbc.drivers()]
    
    for driver in drivers:
        if driver in available_drivers:
            logger.info(f"Auto-detected ODBC driver: {driver}")
            return driver
    
    # If no preferred driver found, return first SQL Server driver
    sql_drivers = [d for d in available_drivers if 'SQL Server' in d or 'sql' in d.lower()]
    if sql_drivers:
        logger.info(f"Using available ODBC driver: {sql_drivers[0]}")
        return sql_drivers[0]
    
    raise Exception("No ODBC Driver for SQL Server found. Please install one.")


def _odbc_conn_str_from_template(template: str, database: str) -> str:
    """Replace DATABASE=... in template with target database name."""
    t = (template or "").strip()
    if not t:
        return ""
    if re.search(r"(?i)DATABASE\s*=", t):
        return re.sub(r"(?i)DATABASE\s*=[^;]+", f"DATABASE={database}", t, count=1)
    sep = "" if t.endswith(";") else ";"
    return f"{t}{sep}DATABASE={database};"


def get_sql_connection(database: str) -> pyodbc.Connection:
    """
    Create SQL Server connection intelligently:
    - If SQL_CONN_TEMPLATE is set: use it and swap DATABASE= to the requested database.
    - Else: auto-detect ODBC driver, use SQL_SERVER / USERNAME / PASSWORD (or Windows auth).
    """
    try:
        if SQL_CONN_TEMPLATE:
            conn_str = _odbc_conn_str_from_template(SQL_CONN_TEMPLATE, database)
            auth_method = "SQL Connection template (KPI_SQL_CONN_TEMPLATE / default)"
            logger.debug(f"Connecting to {database} using {auth_method}")
            return pyodbc.connect(conn_str, timeout=30)

        # Auto-detect driver if not specified
        driver = SQL_DRIVER if SQL_DRIVER else detect_odbc_driver()
        
        # Build connection string
        conn_str_parts = [
            f"DRIVER={{{driver}}};",
            f"SERVER={SQL_SERVER};",
            f"DATABASE={database};"
        ]
        
        # Use SQL Authentication if credentials provided
        if USERNAME and PASSWORD:
            conn_str_parts.append(f"UID={USERNAME};")
            conn_str_parts.append(f"PWD={PASSWORD};")
            auth_method = "SQL Authentication"
        else:
            conn_str_parts.append("Trusted_Connection=yes;")
            auth_method = "Windows Authentication"
        
        # Handle SSL/Encryption for ODBC Driver 18+
        # Driver 18 requires encryption by default, but may fail with self-signed certificates
        if "18" in driver:
            # Trust server certificate for self-signed certificates
            conn_str_parts.append("Encrypt=yes;")
            conn_str_parts.append("TrustServerCertificate=yes;")
        elif "17" in driver or "13" in driver:
            # Older drivers - encryption optional
            conn_str_parts.append("Encrypt=optional;")
        
        conn_str = ''.join(conn_str_parts)
        
        logger.debug(f"Connecting to {database} using {auth_method}")
        return pyodbc.connect(conn_str, timeout=30)
    except Exception as e:
        logger.error(f"Failed to connect to {database}: {e}")
        raise


def get_table_columns(connection: pyodbc.Connection, table_name: str) -> set:
    """
    Query SQL Server to get column names for a table.
    Returns set of column names, or empty set if table doesn't exist.
    """
    try:
        cursor = connection.cursor()
        # Use INFORMATION_SCHEMA to get column names
        query = """
            SELECT COLUMN_NAME 
            FROM INFORMATION_SCHEMA.COLUMNS 
            WHERE TABLE_NAME = ?
            ORDER BY ORDINAL_POSITION
        """
        cursor.execute(query, table_name)
        columns = {row[0].strip() if row[0] else row[0] for row in cursor.fetchall()}  # Trim whitespace
        cursor.close()
        return columns
    except Exception as e:
        logger.warning(f"Error getting columns for table {table_name}: {e}")
        return set()


def get_table_column_types(connection: pyodbc.Connection, table_name: str) -> dict:
    """
    Get column names and their data types from SQL Server table.
    Returns dict mapping column_name -> data_type.
    """
    try:
        cursor = connection.cursor()
        query = """
            SELECT COLUMN_NAME, DATA_TYPE 
            FROM INFORMATION_SCHEMA.COLUMNS 
            WHERE TABLE_NAME = ?
            ORDER BY ORDINAL_POSITION
        """
        cursor.execute(query, table_name)
        column_types = {row[0].strip(): row[1] for row in cursor.fetchall()}
        cursor.close()
        return column_types
    except Exception as e:
        logger.warning(f"Error getting column types for table {table_name}: {e}")
        return {}


def table_exists(connection: pyodbc.Connection, table_name: str) -> bool:
    """
    Check if a table exists in the database.
    """
    try:
        cursor = connection.cursor()
        query = """
            SELECT COUNT(*) 
            FROM INFORMATION_SCHEMA.TABLES 
            WHERE TABLE_NAME = ?
        """
        cursor.execute(query, table_name)
        exists = cursor.fetchone()[0] > 0
        cursor.close()
        return exists
    except Exception as e:
        logger.warning(f"Error checking table existence {table_name}: {e}")
        return False


def generate_record_key(result_val, time_val, object_val) -> str:
    """
    Generate unique record key: ResultDate + ResultTime + ObjectName.
    One record per hour per object — used for deduplication before insert.
    """
    r = str(result_val or '').strip()
    t = str(time_val or '').strip()
    o = str(object_val or '').strip()
    return f"{r}|{t}|{o}"


def get_existing_record_keys(connection: pyodbc.Connection, table_name: str,
                             result_col: str, time_col: str, object_col: str) -> set:
    """
    Get existing (Result, Time, Object Name) keys from table.
    Used for deduplication: skip insert if key already exists.
    """
    try:
        cursor = connection.cursor()
        q = f"SELECT [{result_col}], [{time_col}], [{object_col}] FROM [{table_name}]"
        cursor.execute(q)
        keys = set()
        for row in cursor.fetchall():
            k = generate_record_key(row[0], row[1], row[2])
            if k and k != "||":
                keys.add(k)
        cursor.close()
        return keys
    except Exception as e:
        logger.warning(f"Error getting existing record keys for {table_name}: {e}")
        return set()


def validate_no_duplicate_keys(connection: pyodbc.Connection, table_name: str,
                              object_col: str, time_col: str) -> None:
    """
    After import: ensure no duplicate (Object Name, Time) in table.
    If any group has COUNT(*) > 1, raise and halt.
    """
    try:
        cursor = connection.cursor()
        q = f"SELECT [{object_col}], [{time_col}], COUNT(*) AS cnt FROM [{table_name}] GROUP BY [{object_col}], [{time_col}] HAVING COUNT(*) > 1"
        cursor.execute(q)
        rows = cursor.fetchall()
        cursor.close()
        if rows:
            dup_list = [f"({r[0]!r}, {r[1]!r})" for r in rows[:10]]
            msg = f"Validation failed: duplicate (Object Name, Time) in [{table_name}]. Count: {len(rows)}. Examples: {dup_list}"
            logger.error(msg)
            raise RuntimeError(msg)
    except RuntimeError:
        raise
    except Exception as e:
        logger.warning(f"Validation query failed (non-fatal): {e}")


def ensure_record_key_unique_index(connection: pyodbc.Connection, table_name: str,
                                   result_col: str, time_col: str, object_col: str):
    """
    Ensure UNIQUE index on (Result, Time, Object Name) for one-record-per-hour-per-object.
    Database-level protection against duplicates.
    """
    try:
        cursor = connection.cursor()
        idx_name = f"IX_{table_name}_record_key_unique".replace(" ", "_")[:128]
        check_q = """
            SELECT COUNT(*) FROM sys.indexes i
            WHERE i.object_id = OBJECT_ID(?) AND i.name = ?
        """
        cursor.execute(check_q, (table_name, idx_name))
        if cursor.fetchone()[0] > 0:
            cursor.close()
            return
        try:
            create_q = f"CREATE UNIQUE NONCLUSTERED INDEX [{idx_name}] ON [{table_name}] ([{result_col}], [{time_col}], [{object_col}])"
            cursor.execute(create_q)
            connection.commit()
            logger.info(f"Created UNIQUE index on (Result, Time, Object Name) for {table_name}")
        except pyodbc.ProgrammingError as e:
            if 'duplicate' in str(e).lower():
                logger.warning(f"Duplicate keys in {table_name}. Cannot add unique index. Existing row_hash protection will apply.")
                connection.rollback()
            else:
                raise
        cursor.close()
    except Exception as e:
        logger.warning(f"Error ensuring record key unique index for {table_name}: {e}")


def generate_row_hash(row_data: tuple) -> str:
    """
    Generate SHA256 hash from entire row content for duplicate detection.
    Normalizes data to ensure consistent hashing (handles NULL, whitespace, types).
    CRITICAL: Hash must match exactly what gets inserted into database.
    """
    # Normalize each value: convert to string, trim whitespace, handle NULL
    # Use consistent representation for same logical values
    normalized_values = []
    for val in row_data:
        if val is None or pd.isna(val) or (isinstance(val, str) and val.strip() == ''):
            normalized_values.append('')
        else:
            # Convert to string with consistent formatting
            val_str = str(val).strip()
            
            # Normalize numeric values to avoid float precision issues
            try:
                # Try to convert to float first, then back to string for consistency
                float_val = float(val_str)
                # Use consistent decimal representation (remove trailing zeros)
                if float_val == int(float_val):
                    normalized_values.append(str(int(float_val)))
                else:
                    normalized_values.append(f"{float_val:.10f}".rstrip('0').rstrip('.'))
            except (ValueError, TypeError):
                # Not a number, use string as-is (case-sensitive for exact match)
                normalized_values.append(val_str)
    
    # Create hash from normalized values - use consistent separator
    row_str = '|||'.join(normalized_values)  # Use triple separator to avoid conflicts
    return hashlib.sha256(row_str.encode('utf-8')).hexdigest()


def get_existing_hashes(connection: pyodbc.Connection, table_name: str) -> set:
    """
    Get all existing row hashes from the table.
    Assumes table has a 'row_hash' column.
    Uses efficient query with WHERE clause to filter NULLs.
    """
    try:
        cursor = connection.cursor()
        query = f"SELECT row_hash FROM [{table_name}] WHERE row_hash IS NOT NULL"
        cursor.execute(query)
        hashes = {row[0] for row in cursor.fetchall() if row[0]}
        cursor.close()
        return hashes
    except Exception as e:
        logger.warning(f"Error getting existing hashes for {table_name}: {e}")
        return set()


def ensure_hash_index(connection: pyodbc.Connection, table_name: str):
    """
    Ensure there's a UNIQUE index on row_hash column for duplicate prevention.
    Creates unique index if it doesn't exist. This provides database-level duplicate protection.
    """
    try:
        cursor = connection.cursor()
        
        # First, check if unique constraint/index already exists
        check_query = """
            SELECT COUNT(*) 
            FROM sys.indexes i
            INNER JOIN sys.index_columns ic ON i.object_id = ic.object_id AND i.index_id = ic.index_id
            INNER JOIN sys.columns c ON ic.object_id = c.object_id AND ic.column_id = c.column_id
            WHERE i.object_id = OBJECT_ID(?)
            AND c.name = 'row_hash'
            AND i.is_unique = 1
        """
        cursor.execute(check_query, table_name)
        if cursor.fetchone()[0] > 0:
            cursor.close()
            return  # Unique index already exists
        
        # Try to create unique index (will fail if duplicates exist)
        try:
            index_query = f"CREATE UNIQUE NONCLUSTERED INDEX IX_{table_name}_row_hash_unique ON [{table_name}] (row_hash)"
            cursor.execute(index_query)
            connection.commit()
            logger.info(f"Created UNIQUE index on row_hash for {table_name}")
        except pyodbc.ProgrammingError as e:
            if 'duplicate' in str(e).lower() or 'duplicate key' in str(e).lower():
                logger.warning(f"Duplicate row_hashes found in {table_name}. Cannot create unique index. Please clean duplicates first.")
                # Create non-unique index instead for performance
                try:
                    index_query = f"CREATE NONCLUSTERED INDEX IX_{table_name}_row_hash ON [{table_name}] (row_hash)"
                    cursor.execute(index_query)
                    connection.commit()
                    logger.info(f"Created non-unique index on row_hash for {table_name}")
                except:
                    pass
            else:
                raise
        
        cursor.close()
    except Exception as e:
        logger.warning(f"Error ensuring hash index for {table_name}: {e}")
        # Don't fail - index is for performance, not correctness
        # Check if index exists
        query = """
            SELECT COUNT(*) 
            FROM sys.indexes 
            WHERE object_id = OBJECT_ID(?) 
            AND name = 'IX_row_hash'
        """
        cursor.execute(query, table_name)
        if cursor.fetchone()[0] == 0:
            # Create index on row_hash for faster lookups
            try:
                index_query = f"CREATE NONCLUSTERED INDEX IX_row_hash ON [{table_name}] (row_hash)"
                cursor.execute(index_query)
                connection.commit()
                logger.debug(f"Created index on row_hash for {table_name}")
            except Exception as idx_error:
                # Index might already exist or permission issue - log and continue
                connection.rollback()
                logger.debug(f"Could not create index on row_hash for {table_name}: {idx_error}")
        cursor.close()
    except Exception as e:
        logger.debug(f"Error ensuring hash index for {table_name}: {e}")


def ensure_tracking_table():
    """
    Ensure the file tracking table exists.
    Creates it if it doesn't exist.
    """
    connection = None
    try:
        connection = get_sql_connection(TRACKING_DB)
        cursor = connection.cursor()
        
        # Check if table exists
        query = f"""
            SELECT COUNT(*) 
            FROM INFORMATION_SCHEMA.TABLES 
            WHERE TABLE_NAME = '{TRACKING_TABLE}'
        """
        cursor.execute(query)
        if cursor.fetchone()[0] == 0:
            # Create tracking table
            create_query = f"""
                CREATE TABLE [{TRACKING_TABLE}] (
                    [file_path] NVARCHAR(500) PRIMARY KEY,
                    [file_name] NVARCHAR(255) NOT NULL,
                    [file_size] BIGINT,
                    [file_hash] NVARCHAR(64),
                    [table_name] NVARCHAR(255),
                    [database] NVARCHAR(100),
                    [rows_inserted] INT DEFAULT 0,
                    [rows_skipped] INT DEFAULT 0,
                    [status] NVARCHAR(50) DEFAULT 'Success',
                    [processed_at] DATETIME2 DEFAULT GETDATE(),
                    [last_modified] DATETIME2,
                    [error_message] NVARCHAR(MAX)
                )
            """
            cursor.execute(create_query)
            connection.commit()
            logger.info(f"Created file tracking table: {TRACKING_TABLE}")
            
            # Create index on file_name for faster lookups
            try:
                index_query = f"CREATE NONCLUSTERED INDEX IX_file_name ON [{TRACKING_TABLE}] (file_name)"
                cursor.execute(index_query)
                connection.commit()
            except:
                pass
        
        cursor.close()
    except Exception as e:
        logger.error(f"Error ensuring tracking table: {e}")
    finally:
        if connection:
            connection.close()


def get_file_hash(file_path: str) -> str:
    """
    Generate hash of file content for duplicate detection.
    Uses file size and modification time for fast comparison.
    """
    try:
        stat = os.stat(file_path)
        # Use file size and modification time for hash
        file_info = f"{stat.st_size}_{stat.st_mtime}"
        return hashlib.md5(file_info.encode('utf-8')).hexdigest()
    except Exception as e:
        logger.warning(f"Error getting file hash for {file_path}: {e}")
        return ""


def is_file_processed(file_path: str, file_hash: str = None) -> Tuple[bool, Optional[Dict]]:
    """
    Check if file has been processed before.
    
    Returns:
        (is_processed, file_info_dict)
    """
    connection = None
    try:
        if file_hash is None:
            file_hash = get_file_hash(file_path)
        
        connection = get_sql_connection(TRACKING_DB)
        cursor = connection.cursor()
        
        query = f"""
            SELECT file_path, file_hash, status, rows_inserted, processed_at, error_message
            FROM [{TRACKING_TABLE}]
            WHERE file_path = ? OR file_hash = ?
        """
        cursor.execute(query, file_path, file_hash)
        row = cursor.fetchone()
        cursor.close()
        
        if row:
            return True, {
                'file_path': row[0],
                'file_hash': row[1],
                'status': row[2],
                'rows_inserted': row[3],
                'processed_at': row[4],
                'error_message': row[5]
            }
        return False, None
    except Exception as e:
        logger.warning(f"Error checking file processing status: {e}")
        return False, None
    finally:
        if connection:
            connection.close()


def mark_file_processed(file_path: str, table_name: str, database: str,
                       rows_inserted: int, rows_skipped: int,
                       status: str = 'Success', error_message: str = None):
    """
    Mark file as processed in tracking table.
    """
    connection = None
    try:
        file_hash = get_file_hash(file_path)
        file_name = os.path.basename(file_path)
        file_size = os.path.getsize(file_path) if os.path.exists(file_path) else 0
        last_modified = datetime.fromtimestamp(os.path.getmtime(file_path)) if os.path.exists(file_path) else datetime.now()
        
        connection = get_sql_connection(TRACKING_DB)
        cursor = connection.cursor()
        
        # Check if record exists
        check_query = f"SELECT COUNT(*) FROM [{TRACKING_TABLE}] WHERE file_path = ?"
        cursor.execute(check_query, file_path)
        exists = cursor.fetchone()[0] > 0
        
        if exists:
            # Update existing record
            update_query = f"""
                UPDATE [{TRACKING_TABLE}]
                SET rows_inserted = ?,
                    rows_skipped = ?,
                    status = ?,
                    error_message = ?,
                    processed_at = GETDATE(),
                    file_hash = ?,
                    last_modified = ?
                WHERE file_path = ?
            """
            cursor.execute(update_query, rows_inserted, rows_skipped, status, error_message, 
                         file_hash, last_modified, file_path)
        else:
            # Insert new record
            insert_query = f"""
                INSERT INTO [{TRACKING_TABLE}]
                (file_path, file_name, file_size, file_hash, table_name, [database],
                 rows_inserted, rows_skipped, status, error_message, last_modified)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
            cursor.execute(insert_query, file_path, file_name, file_size, file_hash,
                         table_name, database, rows_inserted, rows_skipped, status,
                         error_message, last_modified)
        
        connection.commit()
        cursor.close()
    except Exception as e:
        logger.error(f"Error marking file as processed: {e}")
        if connection:
            connection.rollback()
    finally:
        if connection:
            connection.close()


def get_unique_constraint_columns(connection: pyodbc.Connection, table_name: str) -> list:
    """
    Get columns that are part of unique constraints in the table.
    Returns list of column names that form unique keys.
    """
    try:
        cursor = connection.cursor()
        query = """
            SELECT COLUMN_NAME
            FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE kcu
            INNER JOIN INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
                ON kcu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
            WHERE tc.TABLE_NAME = ?
                AND tc.CONSTRAINT_TYPE = 'UNIQUE'
            ORDER BY kcu.ORDINAL_POSITION
        """
        cursor.execute(query, table_name)
        columns = [row[0] for row in cursor.fetchall()]
        cursor.close()
        return columns
    except Exception as e:
        logger.debug(f"Error getting unique constraints for {table_name}: {e}")
        return []


# Column name substrings that must be stored as FLOAT (KPIs: rates, traffic). Prevents int truncation.
KPI_FLOAT_PATTERNS = (
    "Answer Rate", "Completion Rate", "Seizure Traffic", "Traffic (Erl)",
    "Cong (%)", "Overflow Ratio", "UTIL (%)", "Availability Rate", "Traffic (%)",
)


def infer_sql_type(series: pd.Series, column_name: str = "") -> str:
    """
    Infer SQL Server data type from pandas Series.
    Handles string representations of numbers and dates.
    KPI columns (rates, traffic) are forced to FLOAT to avoid int truncation.
    """
    cn = (column_name or "").strip()
    for pat in KPI_FLOAT_PATTERNS:
        if pat in cn:
            return "FLOAT"
    # Remove null values for type inference
    non_null = series.dropna()
    if len(non_null) == 0:
        return "NVARCHAR(MAX)"
    non_null_str = non_null.astype(str).str.strip()
    # Try datetime first (most specific)
    try:
        # Try parsing as datetime
        try:
            # format='mixed' avoids noisy inference warnings on heterogeneous datetime strings
            pd.to_datetime(non_null_str, errors='raise', format='mixed')
        except TypeError:
            # Fallback for older pandas versions without format='mixed'
            pd.to_datetime(non_null_str, errors='raise')
        return "DATETIME2"
    except (ValueError, TypeError):
        pass
    
    # Try to convert to numeric types
    try:
        # Check if contains decimal point
        has_decimal = non_null_str.str.contains(r'\.', regex=True, na=False).any()
        
        if has_decimal:
            # Try float
            pd.to_numeric(non_null_str, errors='raise')
            return "FLOAT"
        else:
            # Try integer
            pd.to_numeric(non_null_str, errors='raise')
            return "BIGINT"
    except (ValueError, TypeError):
        pass
    
    # Default to string - check max length
    max_length = non_null_str.str.len().max()
    if max_length <= 50:
        return f"NVARCHAR(50)"
    elif max_length <= 100:
        return f"NVARCHAR(100)"
    elif max_length <= 255:
        return f"NVARCHAR(255)"
    elif max_length <= 500:
        return f"NVARCHAR(500)"
    else:
        return "NVARCHAR(MAX)"


def create_table_from_csv(connection: pyodbc.Connection, table_name: str, df: pd.DataFrame):
    """
    Create a SQL Server table based on CSV DataFrame structure.
    
    Args:
        connection: SQL Server connection
        table_name: Name of table to create
        df: DataFrame with CSV data
    """
    try:
        cursor = connection.cursor()
        
        # Build CREATE TABLE statement
        column_definitions = []
        
        for col in df.columns:
            sql_type = infer_sql_type(df[col], str(col))
            # Escape column name with brackets (handles spaces, special chars, reserved words)
            # Replace any problematic characters in column name
            col_clean = str(col).strip().replace(']', '')  # Remove any existing brackets
            col_name = f"[{col_clean}]"
            column_definitions.append(f"{col_name} {sql_type}")
        
        # Add row_hash column for duplicate detection
        column_definitions.append("[row_hash] NVARCHAR(64)")
        
        # Create table SQL
        create_table_sql = f"""
            CREATE TABLE [{table_name}] (
                {', '.join(column_definitions)}
            )
        """
        
        cursor.execute(create_table_sql)
        connection.commit()
        cursor.close()
        
        logger.info(f"Created table {table_name} with {len(df.columns)} data columns + row_hash")
        logger.info(f"Column types inferred from CSV data")
        
    except Exception as e:
        connection.rollback()
        logger.error(f"Error creating table {table_name}: {e}")
        raise


def _normalize_column_key(name: str) -> str:
    """Normalize column names for tolerant matching (space/underscore/hyphen insensitive)."""
    return re.sub(r"[\s_\-./]+", "", str(name or "").strip().lower())


def _is_bad_dynamic_column_name(name: str) -> bool:
    """
    Guard against malformed headers becoming table columns.
    Reject pure numeric and datetime-literal column names.
    """
    s = str(name or "").strip()
    if not s:
        return True
    low = s.lower()
    if low == "row_hash":
        return False
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return True
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}( \d{2}:\d{2}(:\d{2})?)?", s):
        return True
    if re.fullmatch(r".+\.\d+", s):
        return True
    return False


def ensure_table_columns_from_csv(connection: pyodbc.Connection, table_name: str, df: pd.DataFrame) -> int:
    """
    Add missing CSV columns to an existing table (non-destructive schema evolution).
    Returns number of added columns.
    """
    added_count = 0
    cursor = None
    try:
        existing_columns = get_table_columns(connection, table_name)
        existing_lower = {str(c).strip().lower() for c in existing_columns if c}
        cursor = connection.cursor()
        for col in df.columns:
            col_raw = str(col).strip()
            if not col_raw:
                continue
            if _is_bad_dynamic_column_name(col_raw):
                continue
            if col_raw.lower() in existing_lower:
                continue
            sql_type = infer_sql_type(df[col], col_raw)
            col_safe = col_raw.replace("]", "")
            cursor.execute(f"ALTER TABLE [{table_name}] ADD [{col_safe}] {sql_type}")
            existing_lower.add(col_raw.lower())
            added_count += 1
        if added_count:
            connection.commit()
            logger.info(f"Schema update: added {added_count} missing column(s) to {table_name}")
        if cursor:
            cursor.close()
        return added_count
    except Exception as e:
        if connection:
            connection.rollback()
        logger.warning(f"Schema update failed for table {table_name}: {e}")
        if cursor:
            try:
                cursor.close()
            except Exception:
                pass
        return 0


def ensure_hash_column(connection: pyodbc.Connection, table_name: str):
    """
    Ensure the table has a 'row_hash' column for duplicate detection.
    Creates it if it doesn't exist.
    """
    try:
        cursor = connection.cursor()
        # Check if column exists
        query = """
            SELECT COUNT(*) 
            FROM INFORMATION_SCHEMA.COLUMNS 
            WHERE TABLE_NAME = ? AND COLUMN_NAME = 'row_hash'
        """
        cursor.execute(query, table_name)
        if cursor.fetchone()[0] == 0:
            # Add row_hash column
            alter_query = f"ALTER TABLE [{table_name}] ADD row_hash NVARCHAR(64)"
            cursor.execute(alter_query)
            connection.commit()
            logger.info(f"Added row_hash column to {table_name}")
        cursor.close()
    except Exception as e:
        logger.error(f"Error ensuring hash column for {table_name}: {e}")
        connection.rollback()


# ============================================================================
# CSV PROCESSING FUNCTIONS
# ============================================================================

def _get_column_case_insensitive(df_or_cols, name: str) -> Optional[str]:
    """Return actual column name if exists (case-insensitive), else None. df_or_cols can be DataFrame or list of column names."""
    cols = df_or_cols.columns if hasattr(df_or_cols, 'columns') else (df_or_cols if isinstance(df_or_cols, (list, tuple)) else [])
    lower = name.lower()
    for col in cols:
        c = str(col).strip() if col else ""
        if c and c.lower() == lower:
            return col if hasattr(col, 'strip') else c
    return None


def reorder_import_columns(df: pd.DataFrame) -> pd.DataFrame:
    """
    Enforce stable import column order:
    1) Collection Time
    2) DeviceName
    3) ResourceName
    4) All remaining columns/KPIs in original order
    """
    if df.empty or len(df.columns) == 0:
        return df

    ordered = []
    # Support common source variants (CollectionTime / Collection Time / Time)
    for preferred in ("Collection Time", "DeviceName", "ResourceName"):
        actual = _get_column_case_insensitive(df, preferred)
        if not actual and preferred == "Collection Time":
            actual = _get_column_case_insensitive(df, "CollectionTime") or _get_column_case_insensitive(df, "Time")
        if actual and actual not in ordered:
            ordered.append(actual)

    for c in df.columns:
        if c not in ordered:
            ordered.append(c)

    return df[[c for c in ordered if c in df.columns]]


def _detect_nce_header_row(csv_path: str, max_lines: int = 30) -> int:
    """
    Detect the real CSV header row for NCE files that prepend metadata lines.
    Returns 0 when no better header row is found.
    """
    def _norm(s: str) -> str:
        return re.sub(r"[\s_\-./]+", "", str(s or "").strip().lower())

    try:
        with open(csv_path, "r", encoding="utf-8-sig", errors="ignore") as f:
            for idx in range(max_lines):
                line = f.readline()
                if not line:
                    break
                raw = line.strip()
                if not raw:
                    continue
                # Try common delimiters; choose one that produces multi-column header candidates.
                for delim in (",", "\t", ";", "|"):
                    parts = [p.strip().strip('"').strip("'") for p in raw.split(delim)]
                    if len(parts) < 3:
                        continue
                    norms = {_norm(p) for p in parts if p}
                    has_time = ("collectiontime" in norms) or ("time" in norms)
                    has_device = "devicename" in norms
                    has_resource = ("resourcename" in norms) or ("objectname" in norms)
                    if has_time and (has_device or has_resource):
                        return idx
    except Exception:
        return 0
    return 0


def read_nce_csv(csv_path: str) -> pd.DataFrame:
    """
    Read NCE CSV robustly:
    - auto-detect true header row (skip preface metadata lines)
    - auto-detect delimiter
    """
    header_row = _detect_nce_header_row(csv_path)
    if header_row > 0:
        logger.info(f"Detected header row at line {header_row + 1} for {os.path.basename(csv_path)}")
    return pd.read_csv(
        csv_path,
        dtype=str,
        skiprows=header_row,
        sep=None,
        engine="python",
    )


def aggregate_by_object_per_hour(df: pd.DataFrame, logger_instance=None) -> pd.DataFrame:
    """
    Aggregate CSV to single value per Object Name per hour (Sheet1 pivot logic).
    Per column: SUM all values per (Result, Time, Object_Name) — the total per hour is what gets inserted.

    Applies to ALL numeric columns: every KPI/value column is summed; one row per object per hour.
    Source: Downloaded CSV has multiple rows per object (e.g. MWZASBC01/VMGW:...).
    Output: One row per (Result, Time, Object_Name) with SUM of every column.

    Uses Reliability column as base Object Name, or extracts from Object Name (part before "/").
    """
    log = logger_instance or logger
    if not AGGREGATE_BY_OBJECT_PER_HOUR or df.empty:
        return df

    col_result = _get_column_case_insensitive(df, "Result")
    col_time = _get_column_case_insensitive(df, "Time")
    col_obj = _get_column_case_insensitive(df, "Object Name")
    col_rel = _get_column_case_insensitive(df, "Reliability")

    if not col_result or not col_time:
        log.debug("Aggregate skip: missing Result or Time column")
        return df

    # Base Object Name: Reliability (preferred) or first part of Object Name before "/"
    if col_rel:
        df = df.copy()
        df["_base_object"] = df[col_rel].astype(str).str.strip()
    elif col_obj:
        df = df.copy()
        df["_base_object"] = df[col_obj].astype(str).str.split("/").str[0].str.strip()
    else:
        log.debug("Aggregate skip: no Object Name or Reliability column")
        return df

    # Drop rows with empty Result, Time, or base object
    df = df.dropna(subset=[col_result, col_time], how="any")
    df = df[df[col_result].astype(str).str.strip() != ""]
    df = df[df[col_time].astype(str).str.strip() != ""]
    df = df[df["_base_object"].str.len() > 0]
    df = df[df["_base_object"] != "nan"]
    if df.empty:
        return df

    # All columns except group keys: per column, SUM all values. Total per hour = insert value.
    group_keys = {col_result, col_time, "_base_object"}
    agg_dict = {}
    for c in df.columns:
        if c in group_keys or c == "_base_object":
            continue
        s = pd.to_numeric(df[c], errors="coerce")
        if s.notna().any():
            agg_dict[c] = "sum"
            df[c] = s
        elif col_rel and c == col_rel:
            agg_dict[c] = "first"  # Reliability holds object name when used as base

    if not agg_dict:
        log.debug("Aggregate skip: no numeric columns found")
        return df.drop(columns=["_base_object"], errors="ignore")

    numeric_cols = [c for c in agg_dict if agg_dict[c] == "sum"]

    grouped = df.groupby([col_result, col_time, "_base_object"], dropna=False)
    agg_df = grouped.agg(agg_dict).reset_index()

    # Output Object Name = base object (matches Sheet1 pivot)
    out_obj_col = col_obj if col_obj else "Object Name"
    agg_df[out_obj_col] = agg_df["_base_object"].astype(str)
    agg_df = agg_df.drop(columns=["_base_object"], errors="ignore")

    # Ensure Result and Time are strings for pipeline consistency
    agg_df[col_result] = agg_df[col_result].astype(str)
    agg_df[col_time] = agg_df[col_time].astype(str)

    # Reorder to match original column order where possible
    out_cols = [col_result, col_time]
    if col_obj and col_obj not in out_cols:
        out_cols.append(col_obj)
    if col_rel and col_rel not in out_cols and col_rel in agg_df.columns:
        out_cols.append(col_rel)
    for c in numeric_cols:
        if c in agg_df.columns and c not in out_cols:
            out_cols.append(c)
    for c in agg_df.columns:
        if c not in out_cols:
            out_cols.append(c)
    agg_df = agg_df[[c for c in out_cols if c in agg_df.columns]]

    log.info(f"Aggregated by Object per hour: {len(df)} rows -> {len(agg_df)} rows | per column: sum all, total per hour inserted")
    return agg_df


def process_csv_file(csv_path: str, database: str, table_name: str, source_type: str):
    """
    Process a single CSV file:
    1. Read CSV
    2. Remove empty columns
    3. Match columns with SQL table
    4. Filter duplicates using hash
    5. Insert new rows
    
    Args:
        csv_path: Full path to CSV file
        database: Target database name
        table_name: Target table name
        source_type: 'CS' or 'PS' for logging
    """
    connection = None
    try:
        stats.update_status("Running", "Processing file", csv_path)
        stats.add_activity(f"Processing {os.path.basename(csv_path)}", "INFO", f"Import-{source_type}")
        logger.info(f"Processing: {csv_path} -> {database}.{table_name}")
        
        # Read CSV file
        logger.info(f"Reading CSV file: {csv_path}")
        stats.update_status("Running", "Reading CSV", csv_path)
        df = read_nce_csv(csv_path)
        
        if df.empty:
            logger.warning(f"CSV file is empty: {csv_path}")
            return
        
        logger.info(f"CSV contains {len(df)} rows, {len(df.columns)} columns")
        
        # Remove fully empty columns
        df = df.dropna(axis=1, how='all')
        logger.info(f"After removing empty columns: {len(df.columns)} columns")
        
        # Trim whitespace from column names (common issue with CSV files)
        df.columns = df.columns.str.strip()
        # Drop malformed dynamic header columns (e.g. datetime literals parsed as column names)
        bad_cols = [c for c in df.columns if _is_bad_dynamic_column_name(c)]
        if bad_cols:
            df = df.drop(columns=bad_cols, errors="ignore")
            logger.warning(
                f"Dropped malformed header column(s): {bad_cols[:10]}"
                + ("..." if len(bad_cols) > 10 else "")
            )
        # Canonicalize time column name for downstream dedupe/processing
        if ("Collection Time" not in df.columns) and ("CollectionTime" in df.columns):
            df = df.rename(columns={"CollectionTime": "Collection Time"})
        if ("Collection Time" not in df.columns) and ("Time" in df.columns):
            df = df.rename(columns={"Time": "Collection Time"})
        
        # Keep consistent output shape for all imported TX/IP files.
        # Requested order: Collection Time -> DeviceName -> ResourceName -> other KPIs/fields.
        df = reorder_import_columns(df)
        
        # Remove any empty column names (shouldn't happen, but safety check)
        df = df.loc[:, df.columns != '']
        
        if df.empty or len(df.columns) == 0:
            logger.warning(f"CSV file has no valid columns after processing: {csv_path}")
            return
        
        # Sheet1 pivot: aggregate by Object Name per hour (single value per object per hour)
        df = aggregate_by_object_per_hour(df, logger)
        
        if df.empty:
            logger.warning(f"CSV empty after aggregation: {csv_path}")
            return
        
        # Connect to SQL Server
        connection = get_sql_connection(database)
        
        # Check if table exists, create if it doesn't
        table_was_created = False
        if not table_exists(connection, table_name):
            stats.update_status("Running", "Creating table", csv_path)
            stats.add_activity(f"Creating table {table_name}", "INFO", f"Import-{source_type}")
            logger.info(f"Table {table_name} does not exist in {database}. Creating table from CSV structure...")
            try:
                create_table_from_csv(connection, table_name, df)
                logger.info(f"Successfully created table {table_name}")
                stats.increment_tables_created()
                stats.add_activity(f"Table {table_name} created", "INFO", f"Import-{source_type}")
                table_was_created = True
            except Exception as e:
                logger.error(f"Failed to create table {table_name}: {e}")
                logger.error(traceback.format_exc())
                stats.add_activity(f"Failed to create table {table_name}: {str(e)[:100]}", "ERROR")
                return
        
        # Keep existing tables aligned with incoming CSV schema only when explicitly enabled.
        if (not table_was_created) and AUTO_SCHEMA_EVOLUTION:
            ensure_table_columns_from_csv(connection, table_name, df)

        # Get table columns from SQL Server
        sql_columns = get_table_columns(connection, table_name)
        if not sql_columns:
            logger.warning(f"No columns found for table {table_name}. Skipping file.")
            return
        
        # Get column types for proper data conversion
        column_types_raw = get_table_column_types(connection, table_name)
        # Create case-insensitive lookup for column types
        column_types = {col.lower(): (col, col_type) for col, col_type in column_types_raw.items()}
        
        logger.info(f"SQL table has {len(sql_columns)} columns")
        
        # Keep only columns that exist in both CSV and SQL table
        # Exclude 'row_hash' from matching (it's for deduplication)
        sql_columns_data = sql_columns - {'row_hash'}
        csv_columns = set(df.columns)
        
        # Create tolerant mapping (exact case-insensitive first, then normalized fallback).
        sql_columns_lower = {col.lower(): col for col in sql_columns_data}
        sql_columns_norm = {_normalize_column_key(col): col for col in sql_columns_data}
        matching_pairs = []
        for csv_col in df.columns:
            csv_col_clean = str(csv_col).strip()
            if not csv_col_clean:
                continue
            target_sql_col = sql_columns_lower.get(csv_col_clean.lower())
            if not target_sql_col:
                target_sql_col = sql_columns_norm.get(_normalize_column_key(csv_col_clean))
            if target_sql_col:
                matching_pairs.append((csv_col, target_sql_col))

        if not matching_pairs:
            # If table was just created, this shouldn't happen - log error
            if table_was_created:
                logger.error(f"CRITICAL: Table {table_name} was just created but no columns match!")
                logger.error(f"CSV columns ({len(csv_columns)}): {sorted(list(csv_columns))}")
                logger.error(f"SQL columns ({len(sql_columns_data)}): {sorted(list(sql_columns_data))}")
            else:
                # Log details for debugging
                logger.warning(f"No matching columns between CSV and table {table_name}.")
                logger.warning(f"CSV columns ({len(csv_columns)}): {sorted(list(csv_columns))[:10]}...")  # Show first 10
                logger.warning(f"SQL columns ({len(sql_columns_data)}): {sorted(list(sql_columns_data))[:10]}...")  # Show first 10
            return
        
        # Map back to original names (CSV for DataFrame, SQL for INSERT target).
        matching_columns_csv = [csv_col for csv_col, _ in matching_pairs]
        matching_columns_sql = [sql_col for _, sql_col in matching_pairs]
        
        # Create mapping from CSV column names to SQL column names
        column_mapping = dict(zip(matching_columns_csv, matching_columns_sql))
        
        logger.info(f"Found {len(matching_columns_sql)} matching columns")
        
        # Check for unique constraints and log warning if found
        unique_constraint_cols = get_unique_constraint_columns(connection, table_name)
        if unique_constraint_cols:
            logger.info(f"Table has unique constraints on: {', '.join(unique_constraint_cols)}")
        
        # Filter DataFrame to matching columns only and rename to match SQL column names
        df_filtered = df[matching_columns_csv].copy()
        df_filtered = df_filtered.rename(columns=column_mapping)
        
        # Update matching_columns to use SQL column names for insert query
        matching_columns = matching_columns_sql
        
        # In-memory dedupe: one record per (Result, Time, Object Name) — merge duplicates before insert
        result_col = _get_column_case_insensitive(pd.DataFrame(columns=matching_columns), "Result") or next((c for c in matching_columns if 'result' in c.lower()), None)
        time_col = (
            _get_column_case_insensitive(pd.DataFrame(columns=matching_columns), "Collection Time")
            or _get_column_case_insensitive(pd.DataFrame(columns=matching_columns), "Time")
            or next((c for c in matching_columns if c and c.strip().lower() in ('collection time', 'time')), None)
        )
        object_col = _get_column_case_insensitive(pd.DataFrame(columns=matching_columns), "Object Name") or next((c for c in matching_columns if 'object' in c.lower() and 'name' in c.lower()), None)
        key_cols = [c for c in [result_col, time_col, object_col] if c and c in df_filtered.columns]
        if len(key_cols) == 3:
            before_dedup = len(df_filtered)
            df_filtered = df_filtered.drop_duplicates(subset=key_cols, keep='first')
            if len(df_filtered) < before_dedup:
                logger.info(f"In-memory dedupe: {before_dedup} -> {len(df_filtered)} rows (one per Result+Time+Object)")
            ensure_record_key_unique_index(connection, table_name, result_col, time_col, object_col)
            existing_record_keys = get_existing_record_keys(connection, table_name, result_col, time_col, object_col)
            logger.info(f"Found {len(existing_record_keys)} existing (Result, Time, Object Name) keys in table")
        else:
            key_cols = []
            existing_record_keys = set()
        
        # Ensure row_hash column exists in table
        ensure_hash_column(connection, table_name)
        
        # Ensure UNIQUE index exists for duplicate prevention (database-level protection)
        if ENABLE_UNIQUE_CONSTRAINT:
            ensure_hash_index(connection, table_name)
        
        # Get existing hashes to prevent duplicates (fallback when no Result/Time/Object Name)
        existing_hashes = get_existing_hashes(connection, table_name)
        logger.info(f"Found {len(existing_hashes)} existing row hashes in table (checking for duplicates)")
        
        # Get key column indices for record-key deduplication
        key_col_indices = []
        if key_cols:
            for kc in [result_col, time_col, object_col]:
                if kc and kc in matching_columns:
                    key_col_indices.append(matching_columns.index(kc))
        
        # Generate hashes and filter duplicates (record key + row hash — three protection layers)
        new_rows = []
        new_hashes = []
        duplicate_count = 0
        seen_in_batch = set()  # Track hashes within current batch
        seen_record_keys = set()  # Track (Result, Time, Object Name) within batch
        
        for idx, row in df_filtered.iterrows():
            row_tuple = tuple(row.values)
            
            # Convert row data to match SQL types BEFORE hashing (critical for consistency)
            normalized_row = []
            for idx_col, val in enumerate(row_tuple):
                if pd.isna(val) or val is None or str(val).strip() == '':
                    normalized_row.append(None)
                else:
                    # Get column type for proper conversion
                    col_name_sql = matching_columns[idx_col]
                    col_name_lower = col_name_sql.lower()
                    col_type_info = column_types.get(col_name_lower, (col_name_sql, ''))
                    col_type = col_type_info[1].upper() if isinstance(col_type_info, tuple) else ''
                    
                    val_str = str(val).strip()
                    
                    # Convert based on SQL column type (same as insertion logic)
                    if col_type in ('INT', 'BIGINT', 'SMALLINT', 'TINYINT'):
                        try:
                            normalized_row.append(int(float(val_str)))
                        except (ValueError, TypeError):
                            normalized_row.append(None)
                    elif col_type in ('FLOAT', 'REAL', 'DECIMAL', 'NUMERIC', 'MONEY', 'SMALLMONEY'):
                        try:
                            normalized_row.append(float(val_str))
                        except (ValueError, TypeError):
                            normalized_row.append(None)
                    elif col_type in ('DATETIME', 'DATETIME2', 'DATE', 'TIME', 'SMALLDATETIME'):
                        try:
                            dt = pd.to_datetime(val_str)
                            normalized_row.append(dt)
                        except (ValueError, TypeError):
                            normalized_row.append(None)
                    else:
                        normalized_row.append(val_str if val_str else None)
            
            # Generate hash from normalized (type-converted) data (secondary/audit only when composite key is used)
            normalized_tuple = tuple(normalized_row)
            row_hash = generate_row_hash(normalized_tuple)
            
            # PRIMARY: Composite key (Result, Time, Object Name) — exactly-once per hour per object
            if key_col_indices and len(key_col_indices) == 3:
                rk = generate_record_key(
                    normalized_row[key_col_indices[0]],
                    normalized_row[key_col_indices[1]],
                    normalized_row[key_col_indices[2]]
                )
                if rk in existing_record_keys or rk in seen_record_keys:
                    duplicate_count += 1
                    continue
                seen_record_keys.add(rk)
                # Insert decision is ONLY by composite key; row_hash is not used to block insert
                new_rows.append(normalized_tuple)
                new_hashes.append(row_hash)
                seen_in_batch.add(row_hash)
                continue
            
            # FALLBACK: No composite key — use row_hash for deduplication
            if row_hash not in existing_hashes and row_hash not in seen_in_batch:
                new_rows.append(normalized_tuple)
                new_hashes.append(row_hash)
                seen_in_batch.add(row_hash)
            else:
                duplicate_count += 1
                if row_hash in seen_in_batch:
                    logger.debug(f"Duplicate row found within same file (row {idx})")
        
        if not new_rows:
            logger.info(f"No new rows to insert - all {len(df)} rows are duplicates (already exist in table)")
            return
        
        logger.info(f"Duplicate check complete: {duplicate_count} duplicates found, {len(new_rows)} new rows to insert")
        stats.add_rows_skipped_duplicates(duplicate_count)
        if duplicate_count > 0:
            stats.add_activity(f"{os.path.basename(csv_path)}: {duplicate_count} duplicates, {len(new_rows)} new rows", "INFO", f"Import-{source_type}")
        
        # Prepare insert query
        # Add row_hash to columns for insertion
        columns_with_hash = matching_columns + ['row_hash']
        placeholders = ','.join(['?' for _ in columns_with_hash])
        column_names = ','.join([f'[{col}]' for col in columns_with_hash])
        
        insert_query = f"INSERT INTO [{table_name}] ({column_names}) VALUES ({placeholders})"
        
        # Insert rows with intelligent retry logic and comprehensive error handling
        # This ensures maximum data insertion success rate
        cursor = connection.cursor()
        inserted_count = 0
        skipped_count = 0
        failed_rows = []  # Track failed rows for retry
        
        def insert_row_with_retry(row_data_tuple, row_hash_val, retry_count=0):
            """Insert a single row with retry logic."""
            nonlocal inserted_count, skipped_count
            
            try:
                # Convert row data with proper type conversion
                row_list = []
                for idx, val in enumerate(row_data_tuple):
                    if pd.isna(val) or val is None or str(val).strip() == '':
                        row_list.append(None)
                    else:
                        # Get column type for proper conversion (case-insensitive lookup)
                        col_name_sql = matching_columns[idx]
                        col_name_lower = col_name_sql.lower()
                        col_type_info = column_types.get(col_name_lower, (col_name_sql, ''))
                        col_type = col_type_info[1].upper() if isinstance(col_type_info, tuple) else ''
                        
                        val_str = str(val).strip()
                        
                        # Convert based on SQL column type
                        if col_type in ('INT', 'BIGINT', 'SMALLINT', 'TINYINT'):
                            try:
                                row_list.append(int(float(val_str)))
                            except (ValueError, TypeError):
                                row_list.append(None)
                        elif col_type in ('FLOAT', 'REAL', 'DECIMAL', 'NUMERIC', 'MONEY', 'SMALLMONEY'):
                            try:
                                row_list.append(float(val_str))
                            except (ValueError, TypeError):
                                row_list.append(None)
                        elif col_type in ('DATETIME', 'DATETIME2', 'DATE', 'TIME', 'SMALLDATETIME'):
                            try:
                                dt = pd.to_datetime(val_str)
                                row_list.append(dt)
                            except (ValueError, TypeError):
                                row_list.append(None)
                        else:
                            # String types - ensure it's a valid string
                            row_list.append(val_str if val_str else None)
                
                row_list.append(row_hash_val)
                row_data = tuple(row_list)
                
                # PRIMARY: Before insert — if composite key (Result, Time, Object Name) exists, skip (exactly-once)
                if key_col_indices and len(key_col_indices) == 3:
                    rv0 = row_data_tuple[key_col_indices[0]]
                    rv1 = row_data_tuple[key_col_indices[1]]
                    rv2 = row_data_tuple[key_col_indices[2]]
                    key_check = f"SELECT COUNT(*) FROM [{table_name}] WHERE [{result_col}] = ? AND [{time_col}] = ? AND [{object_col}] = ?"
                    cursor.execute(key_check, (rv0, rv1, rv2))
                    if cursor.fetchone()[0] > 0:
                        skipped_count += 1
                        logger.debug(f"Skipped duplicate (Result, Time, Object Name) already exists)")
                        return True
                else:
                    # Fallback: duplicate check by row_hash
                    quick_check = f"SELECT COUNT(*) FROM [{table_name}] WHERE row_hash = ?"
                    cursor.execute(quick_check, row_hash_val)
                    if cursor.fetchone()[0] > 0:
                        skipped_count += 1
                        logger.debug(f"Skipped duplicate row (hash found in final check)")
                        return True
                
                cursor.execute(insert_query, row_data)
                connection.commit()
                inserted_count += 1
                existing_hashes.add(row_hash_val)  # Update in-memory set
                return True  # Success
                
            except pyodbc.IntegrityError as e:
                connection.rollback()
                error_code = e.args[0] if e.args else ''
                if '23000' in str(error_code) or 'UNIQUE KEY constraint' in str(e) or 'duplicate key' in str(e).lower():
                    # Duplicate - skip
                    skipped_count += 1
                    logger.debug(f"Skipped row due to unique constraint violation: {str(e)[:100]}")
                    return True  # Successfully skipped duplicate
                else:
                    # Other integrity error - retry if attempts left
                    if retry_count < MAX_RETRY_ATTEMPTS:
                        logger.debug(f"Retrying row insertion (attempt {retry_count + 1}/{MAX_RETRY_ATTEMPTS})")
                        time.sleep(RETRY_DELAY_SECONDS)
                        return insert_row_with_retry(row_data_tuple, row_hash_val, retry_count + 1)
                    else:
                        skipped_count += 1
                        logger.warning(f"Failed to insert row after {MAX_RETRY_ATTEMPTS} attempts: {str(e)[:200]}")
                        return False
                        
            except pyodbc.DataError as e:
                connection.rollback()
                if retry_count < MAX_RETRY_ATTEMPTS:
                    logger.debug(f"Retrying row insertion due to data error (attempt {retry_count + 1}/{MAX_RETRY_ATTEMPTS})")
                    time.sleep(RETRY_DELAY_SECONDS)
                    return insert_row_with_retry(row_data_tuple, row_hash_val, retry_count + 1)
                else:
                    skipped_count += 1
                    logger.warning(f"Data type error inserting row after {MAX_RETRY_ATTEMPTS} attempts: {str(e)[:200]}")
                    return False
                    
            except Exception as e:
                connection.rollback()
                if retry_count < MAX_RETRY_ATTEMPTS:
                    logger.debug(f"Retrying row insertion (attempt {retry_count + 1}/{MAX_RETRY_ATTEMPTS}): {str(e)[:100]}")
                    time.sleep(RETRY_DELAY_SECONDS)
                    return insert_row_with_retry(row_data_tuple, row_hash_val, retry_count + 1)
                else:
                    skipped_count += 1
                    logger.warning(f"Error inserting row after {MAX_RETRY_ATTEMPTS} attempts: {str(e)[:200]}")
                    return False
        
        # Process batches with intelligent retry
        for i in range(0, len(new_rows), BATCH_SIZE):
            batch = new_rows[i:i + BATCH_SIZE]
            batch_hashes = new_hashes[i:i + BATCH_SIZE]
            
            batch_inserted = 0
            batch_skipped = 0
            
            for row, row_hash in zip(batch, batch_hashes):
                success = insert_row_with_retry(row, row_hash)
                if success:
                    batch_inserted += 1
                else:
                    failed_rows.append((row, row_hash))
            
            if batch_inserted > 0:
                logger.info(f"Inserted batch: {inserted_count}/{len(new_rows)} rows (skipped {skipped_count} duplicates/errors)")
        
        # Verify data was inserted correctly and check for duplicates
        try:
            if new_hashes:
                # Check a sample of inserted rows
                sample_size = min(100, len(new_hashes))
                sample_hashes = new_hashes[:sample_size]
                placeholders = ','.join(['?' for _ in sample_hashes])
                verify_query = f"SELECT COUNT(*) FROM [{table_name}] WHERE row_hash IN ({placeholders})"
                cursor.execute(verify_query, *sample_hashes)
                verified_count = cursor.fetchone()[0]
                logger.info(f"Verification: {verified_count} out of {sample_size} sample rows verified in database")
                
                # Check for duplicate hashes in table (should be 0 if unique constraint works)
                duplicate_check_query = f"""
                    SELECT row_hash, COUNT(*) as cnt 
                    FROM [{table_name}] 
                    WHERE row_hash IN ({placeholders})
                    GROUP BY row_hash 
                    HAVING COUNT(*) > 1
                """
                cursor.execute(duplicate_check_query, *sample_hashes)
                duplicates = cursor.fetchall()
                if duplicates:
                    logger.warning(f"WARNING: Found {len(duplicates)} duplicate hashes in table {table_name}!")
                    for dup_hash, cnt in duplicates:
                        logger.warning(f"  Hash {dup_hash[:16]}... appears {cnt} times")
        except Exception as e:
            logger.debug(f"Verification check failed: {e}")
        
        # Validation: no duplicate (Object Name, Time) — halt if any found
        if result_col and time_col and object_col and inserted_count > 0:
            try:
                validate_no_duplicate_keys(connection, table_name, object_col, time_col)
                logger.info("Validation passed: no duplicate (Object Name, Time) in table")
            except RuntimeError:
                cursor.close()
                raise
        
        cursor.close()
        
        # Calculate success rate
        total_rows_attempted = len(new_rows)
        success_rate = (inserted_count / total_rows_attempted * 100) if total_rows_attempted > 0 else 0
        
        logger.info(f"Successfully processed {csv_path}: {inserted_count} rows inserted, {skipped_count} skipped (Success rate: {success_rate:.2f}%)")
        
        # Determine status based on success rate
        if success_rate >= 95:
            status = 'Success'
            stats.increment_files_successful()
        elif success_rate >= 50:
            status = 'Partial'
            stats.increment_files_failed(csv_path, f"Partial success: {success_rate:.2f}%", source=f"Import-{source_type}")
            with stats.lock:
                stats.partial_success_files = getattr(stats, 'partial_success_files', 0) + 1
        else:
            status = 'Failed'
            stats.increment_files_failed(csv_path, f"Low success rate: {success_rate:.2f}%", source=f"Import-{source_type}")
        
        stats.add_rows_inserted(inserted_count)
        stats.add_rows_skipped_constraints(skipped_count)
        stats.add_file_history(os.path.basename(csv_path), status, inserted_count, skipped_count, table_name=table_name, database=database)
        stats.add_activity(f"Processed {os.path.basename(csv_path)}: {inserted_count} rows, {success_rate:.1f}% success", "INFO" if status == 'Success' else "WARNING", f"Import-{source_type}")
        
        # Mark file as processed in tracking table
        mark_file_processed(
            csv_path, table_name, database,
            inserted_count, skipped_count,
            status=status,
            error_message=None if status == 'Success' else f"Success rate: {success_rate:.2f}%"
        )
        
    except Exception as e:
        error_msg = f"Error processing {csv_path}: {e}\n{traceback.format_exc()}"
        logger.error(error_msg)
        stats.increment_files_failed(csv_path, str(e), source=f"Import-{source_type}")
        stats.add_file_history(os.path.basename(csv_path), "Failed", 0, 0, table_name=table_name, database=database)
        stats.add_activity(f"Error: {os.path.basename(csv_path)} — {str(e)[:150]}", "ERROR", f"Import-{source_type}")
        
        # Mark file as failed in tracking table
        try:
            mark_file_processed(
                csv_path, table_name, database,
                0, 0,
                status='Failed',
                error_message=str(e)[:500]
            )
        except:
            pass
        
        # Don't raise - continue processing other files
    finally:
        if connection:
            connection.close()
        stats.increment_files_processed()


def scan_and_process_directory(base_dir: str, database: str, source_type: str):
    """
    Scan a directory for CSV files matching the pattern and process them.
    Intelligently scans database for last import time and compares with source files
    to ensure no files are missed. Processes files for hour-1 and any missing files.
    
    Args:
        base_dir: Base directory (CS or PS)
        database: Target database name
        source_type: 'CS' or 'PS' for table naming
    """
    try:
        # Ensure tracking table exists
        ensure_tracking_table()
        
        # Fetch imported slots once per scan (intelligent: last import 1300 → next import 1400+)
        imported_slots = get_imported_slots(database)
        if imported_slots:
            latest = max(imported_slots, key=lambda s: (s[0], s[1]))
            logger.info(f"Last imported slot: {latest[0]} {latest[1]:02d}:00 — will process only newer hours")
            stats.add_activity(f"Last slot {latest[0]} {latest[1]:02d}:00 — importing from next hour", "INFO", f"Import-{source_type}")
        
        files_to_process = []
        today_dir = get_today_path(base_dir)  # Uses IMPORT_DATE if set, else today
        if IMPORT_DATE:
            date_dirs = [today_dir]
        else:
            # Real-time: scan today + yesterday (edge cases near midnight)
            today_str = datetime.now().strftime("%Y%m%d")
            yesterday_str = (datetime.now() - timedelta(days=1)).strftime("%Y%m%d")
            date_dirs = [os.path.join(base_dir, today_str), os.path.join(base_dir, yesterday_str)]

        # Step 1a: Import ALL available downloaded files (all hours 00–23) — all downloaded = all imported
        if IMPORT_ALL_AVAILABLE_HOURS:
            logger.info(f"Scanning all available hours — {len(date_dirs)} date folder(s): {[os.path.basename(d) for d in date_dirs]}")
            stats.add_activity("Scanning all hours — all available → all imported", "INFO", f"Import-{source_type}")
            all_csv = []
            for d in date_dirs:
                if not os.path.exists(d):
                    continue
                all_csv.extend(_list_interval_csv_files(d, source_type))
            all_csv = list(set(all_csv))
            for csv_file in all_csv:
                if csv_file in files_to_process:
                    continue
                file_hash = get_file_hash(csv_file)
                if is_file_processed(csv_file, file_hash)[0]:
                    continue
                if should_skip_file_by_slot(csv_file, database, imported_slots):
                    logger.debug(f"Skipping (slot already imported): {os.path.basename(csv_file)}")
                    stats.increment_files_skipped_already_processed(1)
                    continue
                files_to_process.append(csv_file)
            if all_csv:
                logger.info(f"All-available scan: {len(all_csv)} files found, {len(files_to_process)} to import")

        # Step 1b: Real-time catch-up (when not using all-available) — hour-1, hour-2, ... hour-N
        if not IMPORT_ALL_AVAILABLE_HOURS:
            for hour_off in range(1, REALTIME_CATCHUP_HOURS + 1):
                target_start, target_end = get_target_time_window(hour_off)
                if hour_off == 1:
                    logger.info(f"Target time window: {target_start.strftime('%Y-%m-%d %H:%M')} to {target_end.strftime('%Y-%m-%d %H:%M')} (files ending at {target_end.strftime('%H:00')})")
                stats.add_activity(f"Scanning hour-{hour_off} ({target_end.strftime('%H:00')})", "INFO", f"Import-{source_type}")
                if os.path.exists(today_dir):
                    csv_files = _list_interval_csv_files(today_dir, source_type)
                    for csv_file in csv_files:
                        if not matches_time_window(csv_file, target_start, target_end):
                            continue
                        if csv_file in files_to_process:
                            continue
                        file_hash = get_file_hash(csv_file)
                        is_processed, _ = is_file_processed(csv_file, file_hash)
                        if is_processed:
                            continue
                        if should_skip_file_by_slot(csv_file, database, imported_slots):
                            logger.info(f"Skipping (slot already imported): {os.path.basename(csv_file)}")
                            stats.increment_files_skipped_already_processed(1)
                            continue
                        files_to_process.append(csv_file)

        # Step 2: Intelligent gap detection - find missing files
        if INTELLIGENT_SCAN_ENABLED:
            logger.info("=" * 80)
            logger.info(f"Intelligent scan: Checking for missing files in {source_type} source...")
            stats.add_activity("Intelligent scan: checking for missing files", "INFO", f"Import-{source_type}")
            
            missing_files = find_missing_files(base_dir, database, source_type)
            
            if missing_files:
                logger.info(f"Found {len(missing_files)} missing files that need to be imported")
                stats.add_activity(f"Found {len(missing_files)} missing files to backfill", "INFO", f"Import-{source_type}")
                for missing_file in missing_files:
                    if missing_file in files_to_process:
                        continue
                    if should_skip_file_by_slot(missing_file, database, imported_slots):
                        logger.info(f"Skipping (slot already imported): {os.path.basename(missing_file)}")
                        stats.increment_files_skipped_already_processed(1)
                        continue
                    files_to_process.append(missing_file)
                    logger.info(f"Adding missing file to import queue: {os.path.basename(missing_file)}")
            else:
                logger.info("No missing files found - database is up to date")
                stats.add_activity("No missing files — database up to date", "INFO", f"Import-{source_type}")

            # Step 2b: Slot-level backfill - ensure missing (date, hour) slots are filled
            scan_start, scan_end = get_scan_range(database, source_type)
            missing_slots = find_missing_slots(database, scan_start, scan_end)
            if missing_slots:
                logger.info(f"Missing slots to backfill: {len(missing_slots)} (date, hour) pairs")
                stats.add_activity(f"Slot backfill: {len(missing_slots)} missing slots", "INFO", f"Import-{source_type}")
                available = get_all_available_files(base_dir, scan_start, scan_end)
                for fp, fstart, fend in available:
                    if fp in files_to_process:
                        continue
                    slot = (fend.date(), fend.hour)
                    if slot not in missing_slots:
                        continue
                    file_hash = get_file_hash(fp)
                    if is_file_processed(fp, file_hash)[0]:
                        continue
                    if should_skip_file_by_slot(fp, database, imported_slots):
                        stats.increment_files_skipped_already_processed(1)
                        continue
                    files_to_process.append(fp)
                    logger.info(f"Adding file for missing slot {slot}: {os.path.basename(fp)}")

            logger.info("=" * 80)
        
        if not files_to_process:
            logger.info(f"No new files to process for {source_type}")
            return
        
        logger.info(f"Total files to process: {len(files_to_process)}")
        
        # Update statistics with files found
        current_stats = stats.get_stats()
        if source_type in ("CS", "TX"):
            stats.set_files_found(len(files_to_process), current_stats.get('ps_files_found', 0))
        else:
            stats.set_files_found(current_stats.get('cs_files_found', 0), len(files_to_process))
        
        # Process all files
        for csv_file in files_to_process:
            uniqueid = extract_uniqueid(csv_file)
            
            if not uniqueid:
                logger.warning(f"Could not extract UNIQUEID from: {csv_file}")
                stats.add_activity(f"Skipped (no UNIQUEID): {os.path.basename(csv_file)}", "WARNING", f"Import-{source_type}")
                continue
            
            # Determine table name based on source type
            if source_type in ("CS", "TX"):
                table_name = f"host03_pmresult_{uniqueid}"
            else:  # PS
                table_name = uniqueid
            
            # Process the file
            process_csv_file(csv_file, database, table_name, source_type)
            
            # Update source-specific counters
            if source_type in ("CS", "TX"):
                stats.increment_cs_processed()
            else:
                stats.increment_ps_processed()
            
    except Exception as e:
        error_msg = f"Error scanning directory {base_dir}: {e}\n{traceback.format_exc()}"
        logger.error(error_msg)


# ============================================================================
# DOWNLOAD CYCLE
# ============================================================================

def run_download_cycle(hours_to_fetch=None):
    """
    Run download cycle: fetch KPI CSVs via SFTP (Dynamic ID Discovery), organize by hour.
    hours_to_fetch: list of hours (e.g. ["09","08"]) for proactive pipeline; None = all 24 hours.
    Zero-Gap: Caller must invoke run_import_cycle() immediately after for instant import.
    """
    try:
        with stats.lock:
            stats.download_errors.clear()
        stats.update_status("Running", "Downloading KPI CSVs...", None)
        stats.add_activity("Starting download cycle", "INFO", "Download")
        logger.info("=" * 80)
        logger.info("Starting download cycle" + (f" (hours {hours_to_fetch})" if hours_to_fetch else " (all hours)"))
        logger.info("=" * 80)

        def log_cb(msg: str) -> None:
            stats.add_activity(msg[:300], "INFO", "Download")
            logger.info(msg)

        from core_download import run_download
        result = run_download(BASE_DIR_CS, BASE_DIR_PS, log_callback=log_cb, hours_to_fetch=hours_to_fetch)
        stats.set_download_result(result)

        if result.get("ok"):
            stats.add_activity("Download cycle completed successfully", "INFO", "Download")
            logger.info("Download cycle completed successfully")
        else:
            stats.add_activity("Download completed with errors", "WARNING", "Download")
            logger.warning("Download cycle completed with errors")
    except Exception as e:
        error_msg = str(e)[:200]
        stats.add_activity(f"Download error: {error_msg}", "ERROR", "Download")
        logger.error(f"Download error: {e}", exc_info=True)
        stats.set_download_result({"ok": False, "status": "failed", "tx": {}, "ip": {}, "date": ""})
    finally:
        with stats.lock:
            stats.last_download_at = datetime.now().isoformat()
            stats.next_step = "Import"
            stats.next_step_at = datetime.now().isoformat()
        stats.update_status("Idle", "Download completed. Import starting...", None)


# ============================================================================
# MAIN SCHEDULER LOOP
# ============================================================================

def run_import_cycle():
    """
    Execute one complete import cycle for both TX and IP directories.
    Intelligently processes files based on real-time time window (one hour behind current time).
    Skips files that have already been processed.
    """
    stats.reset()
    stats.start_cycle()
    
    # Get target time window
    target_start, target_end = get_target_time_window()
    current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    stats.add_activity("Import cycle started — Real-time + Intelligent scan", "INFO", "System")
    logger.info("=" * 80)
    logger.info(f"Starting import cycle - Real-time + Intelligent Gap Detection")
    logger.info(f"Current time: {current_time}")
    logger.info(f"Target time window: Files containing data for {target_end.strftime('%Y-%m-%d %H:00')} (hour-1)")
    logger.info(f"Intelligent scan: {'ENABLED' if INTELLIGENT_SCAN_ENABLED else 'DISABLED'}")
    if INTELLIGENT_SCAN_ENABLED:
        logger.info(f"Max backfill hours: {MAX_BACKFILL_HOURS}")
    logger.info("=" * 80)
    
    # Ensure tracking table exists
    ensure_tracking_table()
    
    try:
        # Process TX directory
        stats.update_status("Running", "Processing TX directory", None)
        stats.add_activity("Scanning TX directory for files", "INFO", "Import-TX")
        logger.info("Processing TX directory...")
        scan_and_process_directory(BASE_DIR_CS, DB_CS, "TX")
        
        # Process IP directory
        stats.update_status("Running", "Processing IP directory", None)
        stats.add_activity("Scanning IP directory for files", "INFO", "Import-IP")
        logger.info("Processing IP directory...")
        scan_and_process_directory(BASE_DIR_PS, DB_PS, "IP")
        
    except Exception as e:
        error_msg = f"Error in import cycle: {e}\n{traceback.format_exc()}"
        logger.error(error_msg)
        stats.add_activity(f"Import cycle error: {str(e)[:150]}", "ERROR", "System")
        stats.update_status("Error", "Error occurred", None)
    
    with stats.lock:
        stats.last_import_at = datetime.now().isoformat()
        stats.next_step = "Download"
        stats.next_step_at = datetime.now().isoformat()
    stats.update_status("Idle", "Cycle completed", None)
    stats.add_activity("Import cycle completed", "INFO", "System")
    logger.info("=" * 80)
    logger.info("Import cycle completed")
    logger.info("=" * 80)


def main():
    """
    Autonomous Proactive Pipeline: Intelligent sensing loop.
    - Check server for current & previous hour data every SENSING_CHECK_MINUTES until files found
    - Download (Dynamic ID Discovery) + Import immediately (Zero-Gap)
    - Repeat
    """
    logger.info("CSV Import System started — Autonomous Proactive Pipeline")
    logger.info(f"Sensing check interval: {SENSING_CHECK_MINUTES} min (when no files on server)")
    logger.info(f"TX Directory: {BASE_DIR_CS}")
    logger.info(f"IP Directory: {BASE_DIR_PS}")
    if IMPORT_DATE:
        logger.info(f"Import date: {IMPORT_DATE} (scanning .../TX/{IMPORT_DATE}/HH00 and .../IP/{IMPORT_DATE}/HH00)")
    logger.info(f"SQL Server: {SQL_SERVER}")
    auth_method = "SQL Authentication" if (USERNAME and PASSWORD) else "Windows Authentication"
    logger.info(f"Authentication: {auth_method}")
    if SQL_DRIVER:
        logger.info(f"ODBC Driver: {SQL_DRIVER}")
    else:
        logger.info("ODBC Driver: Auto-detect")

    # Optional strict cleanup on startup.
    if PURGE_UNLISTED_TABLES:
        try:
            purge_unlisted_tables()
        except Exception as e:
            logger.warning(f"Startup purge failed: {e}")

    # Start dashboard in separate thread
    if DASHBOARD_ENABLED:
        dashboard_thread = Thread(target=start_dashboard, daemon=True)
        dashboard_thread.start()
        logger.info(f"Dashboard started at http://localhost:{DASHBOARD_PORT}")
        stats.add_activity(f"Dashboard: http://localhost:{DASHBOARD_PORT}", "INFO", "System")
        stats.add_activity(f"Log file: {LOG_FILE}", "INFO", "System")

    from core_download import (
        sense_server_count_files,
        get_sense_params,
        HOST_IPS,
        PORT,
        USERNAME_SOP,
        PASSWORD_SOP,
        _load_file_ids,
        process_force_download_queue,
        run_force_downloads,
        find_local_gap_hours,
        merge_download_hours,
        get_report_datetime,
    )

    def _ids_signature() -> tuple:
        """Stable signature of current configured IDs for change detection."""
        try:
            cs, ps = _load_file_ids()
            return (tuple(sorted(cs)), tuple(sorted(ps)))
        except Exception:
            return (tuple(), tuple())

    last_ids_sig = _ids_signature()

    def run_full_cycle(hours_to_fetch=None):
        """
        Download + Import (Zero-Gap). Optional strict cleanup at cycle start.
        hours_to_fetch: merged sense hours + gap-fill hours; if None and download on, uses sense-only window.
        """
        if PURGE_UNLISTED_TABLES:
            purge_unlisted_tables()
        if DOWNLOAD_ENABLED:
            if hours_to_fetch is None:
                _, _, _, h = get_sense_params()
                hours_to_fetch = h
            run_download_cycle(hours_to_fetch=hours_to_fetch)
        run_import_cycle()

    while True:
        try:
            # Must-have files: processed every loop before sensing (works even when sense finds zero files).
            fd_t = process_force_download_queue()
            if fd_t:

                def log_cb_fd(msg: str) -> None:
                    stats.add_activity(msg[:300], "INFO", "Download")
                    logger.info(msg)

                force_re = os.environ.get("KPI_FORCE_REDOWNLOAD", "").strip().lower() in ("1", "true", "yes")
                stats.add_activity(f"Force download queue: {len(fd_t)} target(s)", "INFO", "Download")
                logger.info(f"Force download queue: {len(fd_t)} target(s) (bypasses sensing; ID need not be in file_ids.json)")
                run_force_downloads(
                    BASE_DIR_CS,
                    BASE_DIR_PS,
                    fd_t,
                    log_callback=log_cb_fd,
                    force_redownload=force_re,
                )
                run_import_cycle()
                time.sleep(5)
                continue

            gap_hours: list = []
            merged_hours = None
            if DOWNLOAD_ENABLED:
                current_ids_sig = _ids_signature()
                ids_changed = current_ids_sig != last_ids_sig
                if ids_changed:
                    last_ids_sig = current_ids_sig
                    stats.add_activity("Counter IDs updated — forcing immediate download attempt", "INFO", "Download")
                    logger.info("Counter IDs updated — forcing immediate download attempt")
                date, date_plus, remote_base, hours_to_check = get_sense_params()
                report_dt = get_report_datetime()
                date_str = report_dt.strftime("%Y%m%d")
                if GAPFILL_LOCAL_TODAY:
                    gap_hours = find_local_gap_hours(
                        BASE_DIR_CS,
                        BASE_DIR_PS,
                        date_str,
                        report_dt.hour,
                        min_kpi_csv_per_side=GAPFILL_MIN_CSV_PER_SIDE,
                    )
                    if gap_hours:
                        logger.info(
                            f"Gap-fill: local missing/incomplete hours for {date_str} (00–{report_dt.hour:02d}): {gap_hours}"
                        )
                        stats.add_activity(
                            f"Gap-fill: {len(gap_hours)} hour(s) need download — {gap_hours[:20]}"
                            + ("…" if len(gap_hours) > 20 else ""),
                            "INFO",
                            "Download",
                        )
                merged_hours = merge_download_hours(hours_to_check, gap_hours)
                with stats.lock:
                    stats.sensing_status = "Sensing..."
                has_files = False
                sense_count = 0
                files_by_hour: dict = {h: 0 for h in hours_to_check}
                for host_ip in HOST_IPS:
                    hf, cnt, fbh = sense_server_count_files(
                        host_ip, PORT, USERNAME_SOP, PASSWORD_SOP,
                        remote_base, date, date_plus, hours_to_check,
                    )
                    if hf:
                        has_files = True
                        if cnt > sense_count:
                            sense_count = cnt
                            files_by_hour = fbh or files_by_hour
                with stats.lock:
                    stats.last_sense_at = datetime.now().isoformat()
                    stats.sense_files_found = sense_count
                    stats.sense_hours_checked = hours_to_check
                    stats.sense_files_by_hour = files_by_hour or {h: 0 for h in hours_to_check}
                    stats.sensing_status = f"Files found: {sense_count}" if has_files else "No files"
                    if has_files:
                        stats.consecutive_no_files = 0
                    else:
                        stats.consecutive_no_files = getattr(stats, 'consecutive_no_files', 0) + 1
                if has_files:
                    stats.update_status("Running", f"Files found: {sense_count} — starting download now", None)
                    stats.add_activity(f"Files found: {sense_count} for hours {hours_to_check} — download starting immediately", "INFO", "Download")
                    logger.info(f"Files found: {sense_count} for hours {hours_to_check} — starting download immediately")
                if not has_files and not ids_changed and not gap_hours:
                    if getattr(stats, 'consecutive_no_files', 0) >= SENSE_FAIL_THRESHOLD:
                        hr_str = ", ".join(f"{h}:00" for h in hours_to_check)
                        issue_msg = f"Expected files for {hr_str} not found after {SENSE_FAIL_THRESHOLD} sense attempts"
                        stats.download_errors.append({
                            "timestamp": datetime.now().isoformat(),
                            "file": f"hours {hours_to_check}",
                            "error": issue_msg,
                            "error_type": "Server Delay",
                            "source": "Download-Sense",
                            "hour": hours_to_check[0] if hours_to_check else "",
                        })
                        stats.add_activity(issue_msg + " — Server Delay", "WARNING", "Download")
                        logger.warning(issue_msg)
                    wait_sec = SENSING_CHECK_MINUTES * 60
                    with stats.lock:
                        stats.next_step = "Download"
                        stats.next_step_at = (datetime.now() + timedelta(seconds=wait_sec)).isoformat()
                    stats.update_status("Idle", f"No files. Recheck in {SENSING_CHECK_MINUTES} min...", None)
                    logger.info(f"No files for hours {hours_to_check}. Rechecking in {SENSING_CHECK_MINUTES} min...")
                    time.sleep(wait_sec)
                    continue
                if not has_files and ids_changed:
                    stats.update_status("Running", "Counter IDs changed — trying download immediately", None)
                    stats.add_activity(
                        f"No sensed files for hours {hours_to_check}, but IDs changed — forcing download now",
                        "INFO",
                        "Download",
                    )
                    logger.info(f"No sensed files for hours {hours_to_check}, but IDs changed — forcing download now")
                if gap_hours and not has_files:
                    stats.add_activity(
                        f"Gap-fill download: {len(gap_hours)} hour(s) despite no sense match — {gap_hours[:20]}"
                        + ("…" if len(gap_hours) > 20 else ""),
                        "INFO",
                        "Download",
                    )
                    logger.info(f"Gap-fill: downloading missing local hours {gap_hours} (merged with sense window)")

            run_full_cycle(hours_to_fetch=merged_hours if DOWNLOAD_ENABLED else None)
            # Brief wait before next sense to avoid pounding server
            wait_sec = SENSING_CHECK_MINUTES * 60
            with stats.lock:
                stats.next_step = "Download"
                stats.next_step_at = (datetime.now() + timedelta(seconds=wait_sec)).isoformat()
            logger.info(f"Cycle complete. Next sense in {SENSING_CHECK_MINUTES} min...")
            time.sleep(wait_sec)

        except KeyboardInterrupt:
            logger.info("Received interrupt signal. Shutting down gracefully...")
            stats.add_activity("System shutting down", "INFO", "System")
            stats.update_status("Idle", "Stopped", None)
            break
        except Exception as e:
            error_msg = f"Unexpected error in main loop: {e}\n{traceback.format_exc()}"
            logger.error(error_msg)
            stats.add_activity(f"Unexpected error: {str(e)[:150]}", "ERROR", "System")
            time.sleep(60)

    logger.info("CSV Import System stopped")


if __name__ == "__main__":
    main()

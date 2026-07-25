"""
One-shot backfill: download + import a date range, then resume normal pipeline.

Default: 23rd of current month through today (e.g. 20260623-20260630).

Examples:
  .venv\\Scripts\\python.exe backfill_date_range.py
  .venv\\Scripts\\python.exe backfill_date_range.py --start 20260623 --end 20260630
  .venv\\Scripts\\python.exe backfill_date_range.py --download-only
  .venv\\Scripts\\python.exe backfill_date_range.py --import-only --start 20260623 --end 20260630
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta
from typing import List

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from core_download import run_download_date_range


def _default_start(fresh_start: bool = False) -> str:
    today = datetime.now()
    if fresh_start:
        if today.day >= 28:
            return today.replace(day=28).strftime("%Y%m%d")
        # Before the 28th: use previous month's 28th (e.g. Jul 1 -> Jun 28)
        prev_month = today.replace(day=1) - timedelta(days=1)
        return prev_month.replace(day=28).strftime("%Y%m%d")
    return today.replace(day=23).strftime("%Y%m%d")


def _default_end() -> str:
    return datetime.now().strftime("%Y%m%d")


def _iter_dates(start_yyyymmdd: str, end_yyyymmdd: str) -> List[str]:
    start_dt = datetime.strptime(start_yyyymmdd, "%Y%m%d")
    end_dt = datetime.strptime(end_yyyymmdd, "%Y%m%d")
    if start_dt > end_dt:
        raise ValueError(f"Start {start_yyyymmdd} is after end {end_yyyymmdd}")
    out: List[str] = []
    day = start_dt
    while day <= end_dt:
        out.append(day.strftime("%Y%m%d"))
        day += timedelta(days=1)
    return out


def _print_download_summary(results) -> None:
    print("\nDownload summary:")
    for r in results:
        tx = r.get("tx") or r.get("cs") or {}
        ip = r.get("ip") or r.get("ps") or {}
        print(
            f"  {r.get('date')}: TX downloaded={tx.get('downloaded', 0)} "
            f"errors={tx.get('errors', 0)} | IP downloaded={ip.get('downloaded', 0)} "
            f"errors={ip.get('errors', 0)} | status={r.get('status')}"
        )


def _preflight_download_paths(base_cs: str, base_ps: str) -> None:
    """Ensure output drives exist and TX/IP base folders can be created."""
    for label, path in (("TX", base_cs), ("IP", base_ps)):
        drive, _ = os.path.splitdrive(path)
        if drive and not os.path.isdir(drive + os.sep):
            raise SystemExit(
                f"Drive {drive} not found for {label} path: {path}\n"
                "Run this on the production server or set KPI_BASE_CS / KPI_BASE_PS."
            )
        os.makedirs(path, exist_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill download + import for a date range")
    parser.add_argument("--start", default=None, help="YYYYMMDD (default: 23rd or 28th with --fresh-start)")
    parser.add_argument("--end", default=None, help="YYYYMMDD (default: today)")
    parser.add_argument(
        "--fresh-start",
        action="store_true",
        help="Truncate all KPI + tracking tables, then download/import from --start through --end",
    )
    parser.add_argument("--download-only", action="store_true")
    parser.add_argument("--import-only", action="store_true")
    parser.add_argument(
        "--no-resume",
        action="store_true",
        help="Stop after backfill; do not start the normal realtime pipeline",
    )
    args = parser.parse_args()

    start_s = args.start or os.environ.get("KPI_START_DATE") or _default_start(fresh_start=args.fresh_start)
    end_s = args.end or os.environ.get("KPI_END_DATE") or _default_end()

    dates = _iter_dates(start_s, end_s)
    print(f"Backfill range: {start_s} .. {end_s} ({len(dates)} day(s))")
    if args.fresh_start:
        print("FRESH START: all KPI and tracking tables will be truncated first.")

    import app

    def log_cb(msg: str) -> None:
        print(msg)
        app.logger.info(msg)

    if args.fresh_start:
        print("\nPhase 0: Truncate all tables (fresh start)...")
        result = app.truncate_all_kpi_data(clear_tracking=True)
        print(
            f"  Cleared TX={result['tx_tables']} IP={result['ip_tables']} "
            f"tracking={result['tracking_tables']} table(s)"
        )
        if result["errors"]:
            print(f"  Warnings: {len(result['errors'])} table(s) had errors (see log)")

    if not args.import_only:
        _preflight_download_paths(app.BASE_DIR_CS, app.BASE_DIR_PS)
        print("Phase 1: Download all hours for each day...")
        results = run_download_date_range(
            app.BASE_DIR_CS,
            app.BASE_DIR_PS,
            start_s,
            end_s,
            log_callback=log_cb,
            hours_to_fetch=None,
        )
        _print_download_summary(results)

    if not args.download_only:
        print("\nPhase 2: Import each day (row-by-row, row_hash dedup)...")
        app.ensure_tracking_table()
        for date_str in dates:
            print(f"\n--- Importing {date_str} ---")
            app.IMPORT_DATE = date_str
            app.run_import_cycle()
        app.IMPORT_DATE = None
        os.environ.pop("KPI_IMPORT_DATE", None)
        print("\nImport backfill complete.")

    if args.no_resume:
        print("Done (--no-resume). Start normal operation with: .\\run.ps1")
        return 0

    print("\nPhase 3: Starting normal realtime pipeline (port 5001)...")
    app.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

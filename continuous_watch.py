"""
Continuous watcher:
- Periodically scans the SFTP server for KPI IDs embedded in filenames
- Appends newly discovered IDs into file_ids.json under cs/ps
- Triggers a download run immediately when new IDs are detected
"""

import os
import time
from datetime import datetime, timedelta
from typing import Dict, List

from core_download import (
    DAY,
    HR,
    get_sense_params,
    get_report_datetime,
    find_local_gap_hours,
    merge_download_hours,
    run_download,
    auto_update_file_ids_from_server,
    add_counter_ids,
    process_force_download_queue,
    run_force_downloads,
)


def _default_base_dir() -> str:
    return os.path.join(os.environ.get("USERPROFILE", ""), "Documents", "U2020 NBI FILES")


def _parse_manual_counter_text(raw: str) -> Dict[str, List[str]]:
    """
    Parse free-form manual input such as:
        CS Table
        1912976109
        ...
        PS TABLE
        1914306810
        ...
    Returns {"cs":[...], "ps":[...]}.
    """
    cs: List[str] = []
    ps: List[str] = []
    section = "cs"
    for line in raw.splitlines():
        t = line.strip()
        if not t:
            continue
        upper = t.upper()
        if "PS TABLE" in upper or upper == "PS":
            section = "ps"
            continue
        if "CS TABLE" in upper or upper == "CS":
            section = "cs"
            continue
        if t.isdigit():
            if section == "ps":
                ps.append(t)
            else:
                cs.append(t)
    return {"cs": cs, "ps": ps}


def _consume_manual_updates_file(path: str, *, date: str, time_str: str) -> Dict[str, List[str]]:
    """
    Read + apply manual counter updates from text file, then clear the file.
    This allows hot updates while watcher is running.
    """
    if not os.path.exists(path):
        return {"cs": [], "ps": []}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        return {"cs": [], "ps": []}

    if not raw.strip():
        return {"cs": [], "ps": []}

    parsed = _parse_manual_counter_text(raw)
    added = add_counter_ids(parsed["cs"], parsed["ps"], date=date, time_str=time_str)

    # Clear queue only after successful apply.
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("")
    except OSError:
        pass

    return added


def main() -> int:
    interval_seconds = int(os.environ.get("KPI_REFRESH_SECONDS", "300"))
    category_for_new_ids = os.environ.get("KPI_NEW_ID_CATEGORY", "cs").strip().lower() or "cs"
    gapfill = os.environ.get("KPI_GAPFILL_TODAY", "1").strip().lower() not in ("0", "false", "no", "off")
    try:
        gap_min = max(0, int(os.environ.get("KPI_GAPFILL_MIN_CSV", "1")))
    except ValueError:
        gap_min = 1
    base_dir = os.environ.get("KPI_BASE_DIR", _default_base_dir())
    base_dir_cs = os.path.join(base_dir, "CS")
    base_dir_ps = os.path.join(base_dir, "PS")
    manual_updates_file = os.environ.get(
        "KPI_MANUAL_UPDATES_FILE",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "counter_updates.txt"),
    )

    while True:
        # Keep consistent date/time strings with the rest of the pipeline
        report_date = datetime.now() - timedelta(days=DAY, hours=HR)
        date = report_date.strftime("%Y%m%d")
        time_str = report_date.strftime("%H%M")

        _, _, remote_base, hours_to_check = get_sense_params()
        report_dt = get_report_datetime()
        gap_hours: List[str] = []
        if gapfill:
            gap_hours = find_local_gap_hours(
                base_dir_cs,
                base_dir_ps,
                date,
                report_dt.hour,
                min_kpi_csv_per_side=gap_min,
            )
        merged_hours = merge_download_hours(hours_to_check, gap_hours)

        # 0a) Force download: specific CS/PS + date + hour + KPI ID (see force_download_requests.txt)
        fd_t = process_force_download_queue()
        if fd_t:
            force_re = os.environ.get("KPI_FORCE_REDOWNLOAD", "").strip().lower() in ("1", "true", "yes")
            run_force_downloads(
                base_dir_cs,
                base_dir_ps,
                fd_t,
                force_redownload=force_re,
            )
            time.sleep(max(5, interval_seconds))
            continue

        # 0) Manual hot-add queue: paste CS/PS tables into counter_updates.txt
        manual_added = _consume_manual_updates_file(manual_updates_file, date=date, time_str=time_str)

        # 1) Discover + update config immediately
        added = auto_update_file_ids_from_server(
            remote_base=remote_base,
            date=date,
            time_str=time_str,
            category_for_new_ids=category_for_new_ids,
        )

        # 2) One download when: manual IDs, newly discovered IDs, or local gap-filled hours (00→now)
        if (
            manual_added["cs"] or manual_added["ps"]
            or added["cs"] or added["ps"]
            or gap_hours
        ):
            run_download(base_dir_cs=base_dir_cs, base_dir_ps=base_dir_ps, hours_to_fetch=merged_hours)

        time.sleep(max(5, interval_seconds))


if __name__ == "__main__":
    raise SystemExit(main())


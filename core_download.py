"""
KPI CSV Download Module
Downloads hourly KPI CSV files via SFTP, organizes by hour (1300, 1400, etc.),
overwrites existing files for same hour, avoids duplicates, logs all actions.
Autonomous Proactive Pipeline: Dynamic ID discovery from server, smart skip by size.
"""

import json
import os
import re
import shutil
import time
import paramiko
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Callable, Set, Tuple

# ----------------- CONFIG -----------------
DAY = 0
HR = 2
PORT = 22
USERNAME_SOP = "pmsuser"
PASSWORD_SOP = "Tanzania//77"
HOSTS = ["NCE_TX", "NCE_IP"]
HOST_IPS = ["10.91.144.139", "10.91.91.46"]
RETRIES = 2
WAIT_MINUTES = 1

# Regex to extract KPI ID from filename: ..._pmresult_<ID>_<15|30|60>_...
KPI_FILENAME_PATTERN = re.compile(r".*_pmresult_(\d+)_(15|30|60)_.*\.csv", re.I)
KPI_INTERVALS = ("5", "15", "30", "60")

# Only download CSVs on each host whose basename matches one of these prefixes (case-insensitive).
# Empty tuple = no prefix filter (download all pmresult files for configured intervals).
NCE_TX_FILE_PREFIXES: Tuple[str, ...] = ()
NCE_IP_FILE_PREFIXES: Tuple[str, ...] = ()


def nce_filename_matches_prefixes(filename: str, source_label: str) -> bool:
    """True if filename is allowed for TX (host 0) or IP (host 1) based on NCE_*_FILE_PREFIXES."""
    if source_label == "TX":
        prefs = NCE_TX_FILE_PREFIXES
    elif source_label == "IP":
        prefs = NCE_IP_FILE_PREFIXES
    else:
        return True
    if not prefs:
        return True
    base = os.path.basename(filename)
    up = base.upper()
    for raw in prefs:
        p = raw.strip().upper()
        if not p:
            continue
        if up.startswith(p):
            return True
        if f"_{p}_" in up or f"-{p}_" in up:
            return True
    return False


# Strict ID filtering (PRIMARY): only listed IDs are downloaded; DB filled exclusively from these.
# file_ids.json is the source of truth; add IDs there for Proactive Pick (no restart).
# Classification: IDs in FILEID_PS → PS folder; others in FILEID_CS → CS folder.
FILEID_PS = frozenset([
    "1914306901", "117440551", "1912209409", "117496920", "117496838", "117440572",
    "117490518", "117440557", "117440577", "117490522", "117440556",
    "117440578", "117496823", "117490527", "117440606", "117440595", "117490568",
    "117496914", "117440591", "117440600", "117490515", "117496921", "1912209409",
    "117490566", "117440691", "117440692", "1912209416", "1914306762"
])

FILEID_CS = frozenset([
    "477106235", "477106084", "477106129", "477106140", # New IDs
    "1912976109", "1912976113", "335555333", "117490525", "117490563", "335555330",
    "1912976238", "1912976164", "1912975851", "1912975852", "1693700127", "1912975838",
    "1912976027", "1912975859", "1912976266", "1912975885", "1693700182",
    "1693700401", "1693700402", "1912976066", "1912976072", "1912976074", "1912976110", "1912976114",
    "1912976115", "1912977000", "1912977002", "1912993851", "100665798", "1912976127", "1912975968",
    "1912976136", "1912976126", "1912976259", "1912976119", "1912976120", "1912976122",
    "1912976124", "1912976075", "477106083", "1912976076", "1912976180", "1912976117",
    "1912976062", "1912976063", "1693700159"
])


HRS = [f"{i:02d}" for i in range(24)]

# PRIMARY: Strict ID Filtering. file_ids.json is the source of truth.
# Only IDs listed here are downloaded; your DB is filled exclusively from these files.
# Proactive Pick: add IDs to file_ids.json and save — next 5‑min sense picks them up.
FILEIDS_CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "file_ids.json")

# Manual "must have this file" queue: bypasses sensing and does not require ID in file_ids.json.
# Format (one request per line): CS|PS YYYYMMDD HH KPI_ID [interval|all]
#   HH = 00-23 or 0400-style hour folder; interval = 30|60 or all (default: all)
FORCE_DOWNLOAD_QUEUE = os.environ.get(
    "KPI_FORCE_DOWNLOAD_FILE",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "force_download_requests.txt"),
)

# Optional callback for app.py dashboard (set by run_download)
_log_callback: Optional[Callable[[str], None]] = None


def _ensure_file_ids_config() -> None:
    """Create file_ids.json from module constants if missing (one-time init)."""
    if not os.path.exists(FILEIDS_CONFIG):
        try:
            data = {"cs": sorted(FILEID_CS), "ps": sorted(FILEID_PS)}
            with open(FILEIDS_CONFIG, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except OSError:
            pass


def _load_file_ids() -> Tuple[Set[str], Set[str]]:
    """
    Load IDs from file_ids.json and merge with module constants FILEID_CS / FILEID_PS.
    All file processing loops check the first capture group of KPI_FILENAME_PATTERN
    against these sets. New IDs added to FILEID_CS or FILEID_PS in code are automatically
    included—no manual changes to the scanning function or file_ids.json required.
    """
    _ensure_file_ids_config()
    cs = set(FILEID_CS)
    ps = set(FILEID_PS)
    try:
        with open(FILEIDS_CONFIG, "r", encoding="utf-8") as f:
            data = json.load(f)
        cs |= set(str(x) for x in (data.get("cs") or data.get("FILEID_CS") or []))
        ps |= set(str(x) for x in (data.get("ps") or data.get("FILEID_PS") or []))
    except (json.JSONDecodeError, OSError, FileNotFoundError):
        pass
    return (cs, ps)


def _save_file_ids(cs: Set[str], ps: Set[str]) -> None:
    """
    Persist file IDs to file_ids.json while preserving the original JSON *shape*:
    keys remain exactly {"cs": [...], "ps": [...]} and values are string arrays.
    """
    data = {
        "cs": sorted({str(x) for x in cs}),
        "ps": sorted({str(x) for x in ps}),
    }
    with open(FILEIDS_CONFIG, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)


def _extract_ids_from_filenames(filenames: List[str]) -> Set[str]:
    """Extract KPI IDs (first capture group) from remote KPI CSV filenames."""
    ids: Set[str] = set()
    for name in filenames:
        if not name.lower().endswith(".csv"):
            continue
        m = KPI_FILENAME_PATTERN.match(name)
        if not m:
            continue
        ids.add(m.group(1))
    return ids


def auto_update_file_ids_from_server(
    *,
    remote_base: str,
    date: str,
    time_str: str,
    category_for_new_ids: str = "cs",
) -> Dict[str, List[str]]:
    """
    Discover KPI IDs present on the server (from filenames) and add any NEW IDs into
    file_ids.json immediately.

    - Preserves JSON structure: only updates existing "cs"/"ps" arrays.
    - Logs each new ID with its category ("cs" or "ps").
    - Returns {"cs": [...new...], "ps": [...new...]}.

    Notes:
    - If we can't infer PS vs CS from filenames, we default new IDs to `category_for_new_ids`.
    """
    _ensure_file_ids_config()
    existing_cs, existing_ps = _load_file_ids()
    discovered: Set[str] = set()

    for j, h in enumerate(HOSTS):
        transport = None
        sftp = None
        try:
            transport = paramiko.Transport((HOST_IPS[j], PORT))
            transport.connect(username=USERNAME_SOP, password=PASSWORD_SOP)
            sftp = paramiko.SFTPClient.from_transport(transport)
            try:
                files = sftp.listdir(remote_base)
            except Exception:
                files = []
            discovered |= _extract_ids_from_filenames(files)
        except Exception:
            continue
        finally:
            try:
                if sftp is not None:
                    sftp.close()
            except Exception:
                pass
            try:
                if transport is not None:
                    transport.close()
            except Exception:
                pass

    new_ids = discovered - existing_cs - existing_ps
    added_cs: List[str] = []
    added_ps: List[str] = []
    if not new_ids:
        return {"cs": added_cs, "ps": added_ps}

    target = (category_for_new_ids or "cs").strip().lower()
    if target not in ("cs", "ps"):
        target = "cs"

    for nid in sorted(new_ids):
        if target == "ps":
            existing_ps.add(nid)
            added_ps.append(nid)
            write_logs(f"NEW_ID [ps] {nid}", date, time_str)
        else:
            existing_cs.add(nid)
            added_cs.append(nid)
            write_logs(f"NEW_ID [cs] {nid}", date, time_str)

    try:
        _save_file_ids(existing_cs, existing_ps)
    except Exception:
        # If saving fails, we still logged discovery; downloader will not pick up until fixed.
        pass

    return {"cs": added_cs, "ps": added_ps}


def _id_in_allowed(id_val: str, fileid_cs: Set[str], fileid_ps: Set[str]) -> bool:
    """True if ID is in FILEID_CS or FILEID_PS."""
    return id_val in fileid_cs or id_val in fileid_ps


def add_counter_ids(
    cs_ids: List[str],
    ps_ids: List[str],
    *,
    date: str,
    time_str: str,
) -> Dict[str, List[str]]:
    """
    Hot-add counters while tool is running.
    - Updates file_ids.json immediately (preserves {"cs":[...], "ps":[...]} shape)
    - Enforces category mapping (if an ID is added to CS, it's removed from PS, and vice versa)
    - Logs each new addition with category.
    Returns {"cs": [...newly_added...], "ps": [...newly_added...]}.
    """
    _ensure_file_ids_config()
    current_cs, current_ps = _load_file_ids()
    added_cs: List[str] = []
    added_ps: List[str] = []

    # Normalize inputs: keep only digit IDs and de-duplicate while preserving order.
    norm_cs = [x for x in dict.fromkeys(str(v).strip() for v in cs_ids if str(v).strip().isdigit())]
    norm_ps = [x for x in dict.fromkeys(str(v).strip() for v in ps_ids if str(v).strip().isdigit())]

    for cid in norm_cs:
        if cid in current_ps:
            current_ps.remove(cid)
            write_logs(f"MOVE_ID [ps->cs] {cid}", date, time_str)
        if cid not in current_cs:
            current_cs.add(cid)
            added_cs.append(cid)
            write_logs(f"NEW_ID [cs] {cid}", date, time_str)

    for pid in norm_ps:
        if pid in current_cs:
            current_cs.remove(pid)
            write_logs(f"MOVE_ID [cs->ps] {pid}", date, time_str)
        if pid not in current_ps:
            current_ps.add(pid)
            added_ps.append(pid)
            write_logs(f"NEW_ID [ps] {pid}", date, time_str)

    _save_file_ids(current_cs, current_ps)
    return {"cs": added_cs, "ps": added_ps}


# ----------------- HELPERS -----------------
def write_logs(msg: str, date: str, time_str: str) -> None:
    """Write to log file and optionally call dashboard callback."""
    log_dir = os.path.join(os.environ.get("USERPROFILE", ""), "Documents", "LOGS", "U2020 NBI", date)
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, f"Hourly_Huawei_NBI_PM_Export_{time_str}.txt")
    timed_msg = f"{datetime.now().strftime('%d-%b-%Y %H:%M:%S')} | {msg}"
    try:
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(timed_msg + "\n")
    except OSError:
        pass
    print(timed_msg)
    if _log_callback:
        _log_callback(timed_msg)


def create_local_directory(path: str, date: str, time_str: str) -> None:
    """Create directory if not exists."""
    if not os.path.exists(path):
        os.makedirs(path)
        write_logs(f"Created path => {path}", date, time_str)
    else:
        write_logs(f"Directory exists => {path}", date, time_str)


def extract_hour_from_filename(filename: str) -> Optional[str]:
    """
    Extract HHMM from supported file names:
    - ..._<5|15|30|60>_YYYYMMDDHHMM_...
    - PM_IGxxxx_<5|15|30|60>_YYYYMMDDHHMMZ_01.csv
    """
    match = re.search(r"_(?:5|15|30|60)_(\d{12})Z?_", filename, re.I)
    if match:
        return match.group(1)[-4:]  # last 4 = HHMM
    return None


def _interval_from_basename(name: str) -> Optional[str]:
    """
    Return KPI interval from supported filename styles.
    - ..._pmresult_<id>_<interval>_...
    - PM_IGxxxx_<interval>_YYYYMMDDHHMMZ_01.csv
    """
    m = re.search(r"_pmresult_\d+_(5|15|30|60)_", name, re.I)
    if m:
        return m.group(1)
    m = re.search(r"^PM_IG\d+_(5|15|30|60)_\d{12}Z?_", name, re.I)
    if m:
        return m.group(1)
    return None


def _iter_interval_windows(date_yyyymmdd: str, hour_00_23: str, interval_min: str) -> List[Tuple[str, str, str]]:
    """
    Build all start/end windows for one hour and interval.
    Returns list of (start_yyyymmddhhmm, end_yyyymmddhhmm, folder_hhmm).
    Example for 30 at hour 01: [0100->0130 folder 0100, 0130->0200 folder 0130].
    """
    try:
        step = int(interval_min)
    except ValueError:
        return []
    if step <= 0 or 60 % step != 0:
        return []

    base_dt = datetime.strptime(f"{date_yyyymmdd}{hour_00_23}00", "%Y%m%d%H%M")
    windows: List[Tuple[str, str, str]] = []
    for minute in range(0, 60, step):
        start_dt = base_dt + timedelta(minutes=minute)
        end_dt = start_dt + timedelta(minutes=step)
        windows.append((
            start_dt.strftime("%Y%m%d%H%M"),
            end_dt.strftime("%Y%m%d%H%M"),
            start_dt.strftime("%H%M"),
        ))
    return windows


def sense_server_has_files(
    host: str,
    port: int,
    username: str,
    password: str,
    remote_base: str,
    date: str,
    date_plus: str,
    hours_to_check: List[str],
) -> bool:
    """Check if server has any KPI files. Returns True if at least one file exists."""
    has_files, _, _ = sense_server_count_files(
        host, port, username, password, remote_base, date, date_plus, hours_to_check
    )
    return has_files


def sense_server_count_files(
    host: str,
    port: int,
    username: str,
    password: str,
    remote_base: str,
    date: str,
    date_plus: str,
    hours_to_check: List[str],
) -> Tuple[bool, int, Dict[str, int]]:
    """
    Proactive Sensing: Count KPI files on server per hour.
    Returns (has_files, total_count, files_by_hour) — e.g. {"18":600,"17":600,"16":600}.
    """
    empty: Dict[str, int] = {h: 0 for h in hours_to_check}
    fileid_cs, fileid_ps = _load_file_ids()
    try:
        transport = paramiko.Transport((host, port))
        transport.connect(username=username, password=password)
        sftp = paramiko.SFTPClient.from_transport(transport)
        try:
            files = sftp.listdir(remote_base)
        except Exception:
            return (False, 0, empty)
        finally:
            sftp.close()
            transport.close()
        # Dynamic ID filtering: first capture group of KPI_FILENAME_PATTERN checked against
        # FILEID_CS and FILEID_PS (loaded via _load_file_ids(); includes module constants).
        allowed_ids = fileid_cs | fileid_ps
        files_by_hour: Dict[str, int] = {h: 0 for h in hours_to_check}
        for hr in hours_to_check:
            next_hr = HRS[(int(hr) + 1) % 24] if int(hr) < 23 else "00"
            dp = date_plus if int(hr) == 23 else date
            suffix = f"{date}{hr}00_{dp}{next_hr}00"
            for f in files:
                if suffix in f and f.lower().endswith(".csv"):
                    m = KPI_FILENAME_PATTERN.match(f)
                    if m and m.group(1) in allowed_ids:
                        files_by_hour[hr] = files_by_hour.get(hr, 0) + 1
        total = sum(files_by_hour.values())
        return (total > 0, total, files_by_hour)
    except Exception:
        return (False, 0, empty)


# Error type constants for intelligent categorization
ERR_FILE_NOT_FOUND = "File Not Found"
ERR_CONNECTION = "Connection Error"
ERR_TIMEOUT = "Timeout"
ERR_PERMISSION = "Permission Error"
ERR_OTHER = "Other Error"


def _sftp_connect_diagnostics(exc: BaseException, transport: Optional[paramiko.Transport] = None) -> str:
    """
    Extra context when SSH password auth succeeds but SFTP fails (common on NCE with expired passwords).
    """
    err = str(exc)
    low = err.lower()
    parts: List[str] = []
    if "eof" in low and ("negotiation" in low or "expecting" in low):
        parts.append(
            "SFTP failed after SSH login. If the auth banner mentioned an expired password, change the "
            "service account password on the NCE node and update it in core_download.py (or env). "
            "Otherwise check sshd: SFTP subsystem enabled, account not shell-only without SFTP."
        )
    if transport is not None:
        banner = getattr(transport, "auth_banner", None)
        if banner:
            parts.append(f"Server auth banner: {banner!r}")
    if not parts:
        return ""
    return " " + " ".join(parts)


def sftp_downloader(
    remote_file: str,
    local_file: str,
    host: str,
    port: int,
    username: str,
    password: str,
    date: str,
    time_str: str,
    retries: int = RETRIES,
    wait_minutes: int = WAIT_MINUTES,
    *,
    force: bool = False,
) -> tuple:
    """
    Download file via SFTP.
    Efficiency Guard: Skips download if local file exists with same size as remote.
    Returns (status, error_type, error_msg):
      - (True, None, None) on success
      - (None, None, None) if skipped (file exists locally with same size)
      - (False, error_type, error_msg) on failure
    """
    attempt = 0
    last_error_type = ERR_OTHER
    last_error_msg = ""
    while attempt <= retries:
        transport = None
        sftp = None
        try:
            transport = paramiko.Transport((host, port))
            transport.connect(username=username, password=password)
            sftp = paramiko.SFTPClient.from_transport(transport)
            try:
                remote_stat = sftp.stat(remote_file)
                remote_size = remote_stat.st_size
            except FileNotFoundError:
                attempt += 1
                last_error_type = ERR_FILE_NOT_FOUND
                last_error_msg = f"File not found on source (attempt {attempt}/{retries})"
                write_logs(f"Error {remote_file} not found (attempt {attempt}/{retries})", date, time_str)
                if attempt <= retries:
                    continue
                return (False, last_error_type, last_error_msg)

            # Efficiency Guard: skip if local exists with same size (unless force re-download)
            if (
                not force
                and os.path.exists(local_file)
                and os.path.getsize(local_file) == remote_size
            ):
                write_logs(f"SKIP Same size => {local_file}", date, time_str)
                return (None, None, None)

            sftp.get(remote_file, local_file)
            write_logs(f"OK Download completed => {local_file}", date, time_str)
            return (True, None, None)
        except (paramiko.SSHException, OSError) as e:
            attempt += 1
            err_str = str(e).lower()
            if "timeout" in err_str or "timed out" in err_str:
                last_error_type = ERR_TIMEOUT
            elif "connection" in err_str or "refused" in err_str:
                last_error_type = ERR_CONNECTION
            elif "permission" in err_str or "access" in err_str:
                last_error_type = ERR_PERMISSION
            else:
                last_error_type = ERR_CONNECTION
            last_error_msg = str(e)[:300]
            write_logs(f"Error: {e} (attempt {attempt}/{retries}){_sftp_connect_diagnostics(e, transport)}", date, time_str)
            if attempt <= retries:
                write_logs(f"Retrying after {wait_minutes} minutes...", date, time_str)
                time.sleep(wait_minutes * 60)
        except Exception as e:
            attempt += 1
            last_error_type = ERR_OTHER
            last_error_msg = str(e)[:300]
            write_logs(f"Error: {e} (attempt {attempt}/{retries}){_sftp_connect_diagnostics(e, transport)}", date, time_str)
            if attempt <= retries:
                write_logs(f"Retrying after {wait_minutes} minutes...", date, time_str)
                time.sleep(wait_minutes * 60)
        finally:
            try:
                if sftp is not None:
                    sftp.close()
            except Exception:
                pass
            try:
                if transport is not None:
                    transport.close()
            except Exception:
                pass

    write_logs(f"FAIL Final failure: Could not fetch => {remote_file}", date, time_str)
    return (False, last_error_type or ERR_OTHER, last_error_msg or "Could not fetch file")


def _normalize_hour_token(token: str) -> Optional[str]:
    """Return '00'..'23' from '5', '05', '0500', '17', etc."""
    t = (token or "").strip()
    if not t.isdigit():
        return None
    if len(t) == 4 and t.endswith("00"):
        hh = int(t[:2])
    elif len(t) <= 2:
        hh = int(t)
    else:
        return None
    if 0 <= hh <= 23:
        return f"{hh:02d}"
    return None


def _date_for_file_end_stamp(date_yyyymmdd: str, hour_str: str) -> str:
    """Second timestamp in filename uses next calendar day when hour is 23."""
    if hour_str == "23":
        d = datetime.strptime(date_yyyymmdd, "%Y%m%d") + timedelta(days=1)
        return d.strftime("%Y%m%d")
    return date_yyyymmdd


def parse_force_download_line(line: str) -> Optional[Dict[str, Any]]:
    """
    One line: CS|PS YYYYMMDD HH KPI_ID [interval|all]
    """
    raw = (line or "").strip()
    if not raw or raw.startswith("#"):
        return None
    parts = raw.split()
    if len(parts) < 4:
        return None
    side = parts[0].upper()
    if side not in ("CS", "PS"):
        return None
    date_part = parts[1]
    if len(date_part) != 8 or not date_part.isdigit():
        return None
    hour_s = _normalize_hour_token(parts[2])
    if not hour_s:
        return None
    kid = parts[3].strip()
    if not kid.isdigit():
        return None
    intervals: Tuple[str, ...]
    if len(parts) >= 5:
        iv = parts[4].strip().lower()
        if iv == "all":
            intervals = KPI_INTERVALS
        elif iv in KPI_INTERVALS:
            intervals = (iv,)
        else:
            return None
    else:
        intervals = KPI_INTERVALS
    return {
        "side": "cs" if side == "CS" else "ps",
        "date": date_part,
        "hour": hour_s,
        "kpi_id": kid,
        "intervals": intervals,
    }


def parse_force_download_text(text: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for line in (text or "").splitlines():
        p = parse_force_download_line(line)
        if p:
            out.append(p)
    return out


def process_force_download_queue(queue_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    Read force-download requests, parse, clear file, return targets.
    Safe to call every cycle; empty/missing file returns [].
    """
    path = queue_path or FORCE_DOWNLOAD_QUEUE
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        return []
    if not raw.strip():
        return []
    targets = parse_force_download_text(raw)
    if not targets:
        write_logs(
            f"Force download queue not cleared (no valid lines): {path}",
            datetime.now().strftime("%Y%m%d"),
            datetime.now().strftime("%H%M"),
        )
        return []
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("")
    except OSError:
        pass
    return targets


def run_force_downloads(
    base_dir_cs: str,
    base_dir_ps: str,
    targets: List[Dict[str, Any]],
    *,
    log_callback: Optional[Callable[[str], None]] = None,
    force_redownload: bool = False,
) -> Dict[str, Any]:
    """
    Download specific remote KPI files by CS/PS, date, hour, and KPI ID.
    Does not require the ID to appear in file_ids.json. Uses the same remote path
    pattern as the bulk downloader. Runs organize step on touched date folders.
    """
    global _log_callback
    prev_cb = _log_callback
    _log_callback = log_callback
    time_str = datetime.now().strftime("%H%M")
    downloaded = 0
    skipped = 0
    errors = 0
    error_list: List[Dict[str, Any]] = []
    recent: List[Dict[str, Any]] = []

    if not targets:
        _log_callback = prev_cb
        return {"ok": True, "downloaded": 0, "skipped": 0, "errors": 0, "targets": 0}

    try:
        for t in targets:
            side = str(t.get("side", "")).lower()
            date = str(t.get("date", ""))
            hour_s = str(t.get("hour", ""))
            kpi_id = str(t.get("kpi_id", ""))
            intervals = t.get("intervals", KPI_INTERVALS)
            if isinstance(intervals, str):
                intervals = (intervals,) if intervals in KPI_INTERVALS else KPI_INTERVALS
            iv_tup = tuple(str(x) for x in intervals) if intervals else KPI_INTERVALS

            if side not in ("cs", "ps") or len(date) != 8 or len(hour_s) != 2 or not kpi_id.isdigit():
                continue

            remote_base = f"/hfs_public/nbi/text/pfm_output/{date}/"
            path_root = base_dir_cs if side == "cs" else base_dir_ps
            path_date = os.path.join(path_root, date)
            create_local_directory(path_date, date, time_str)

            current_hr = hour_s
            next_hr = "00" if current_hr == "23" else HRS[int(current_hr) + 1]
            date_end = _date_for_file_end_stamp(date, current_hr)
            hour_key = current_hr + "00"
            hour_dir = os.path.join(path_date, hour_key)
            os.makedirs(hour_dir, exist_ok=True)

            for j, h in enumerate(HOSTS):
                for interval in iv_tup:
                    remote_file = (
                        f"{remote_base}{h}_pmresult_{kpi_id}_{interval}_"
                        f"{date}{current_hr}00_{date_end}{next_hr}00.csv"
                    )
                    local_file = os.path.join(
                        hour_dir,
                        f"{h}_pmresult_{kpi_id}_{interval}_"
                        f"{date}{current_hr}00_{date_end}{next_hr}00.csv",
                    )
                    st, err_type, err_msg = sftp_downloader(
                        remote_file,
                        local_file,
                        HOST_IPS[j],
                        PORT,
                        USERNAME_SOP,
                        PASSWORD_SOP,
                        date,
                        time_str,
                        force=force_redownload,
                    )
                    if st is True:
                        downloaded += 1
                        recent.append(
                            {
                                "file": os.path.basename(local_file),
                                "time": datetime.now().isoformat(),
                                "source": side.upper(),
                                "force": True,
                            }
                        )
                    elif st is None:
                        skipped += 1
                    else:
                        if err_type == ERR_FILE_NOT_FOUND and interval != "60":
                            skipped += 1
                        else:
                            errors += 1
                            error_list.append(
                                {
                                    "file": os.path.basename(remote_file),
                                    "error_type": err_type,
                                    "error_msg": err_msg or "",
                                    "source": side.upper(),
                                    "hour": hour_key,
                                }
                            )

            write_logs(
                f"Force download done for {side.upper()} {kpi_id} {date} {hour_key} "
                f"intervals={','.join(iv_tup)}",
                date,
                time_str,
            )

            moved, _err = organize_csvs_into_hour_folders(path_date, date, time_str)
            if moved:
                write_logs(f"Organize after force: moved {moved} file(s) under {path_date}", date, time_str)

        ok = errors == 0 or downloaded > 0
        return {
            "ok": ok,
            "downloaded": downloaded,
            "skipped": skipped,
            "errors": errors,
            "error_list": error_list[-50:],
            "recent": recent[-30:],
            "targets": len(targets),
        }
    finally:
        _log_callback = prev_cb


def organize_csvs_into_hour_folders(date_folder_path: str, date: str, time_str: str) -> tuple:
    """
    Move each CSV in date root into folder named by hour (e.g. 1300). Overwrites existing; logs all actions.
    Returns (moved_count, error_count).
    """
    moved = 0
    errors = 0
    if not os.path.isdir(date_folder_path):
        write_logs(f"Skip organize (not a directory): {date_folder_path}", date, time_str)
        return moved, errors
    seen_hour_files = set()
    for name in os.listdir(date_folder_path):
        if not name.lower().endswith(".csv"):
            continue
        src = os.path.join(date_folder_path, name)
        if not os.path.isfile(src):
            continue
        hour = extract_hour_from_filename(name)
        if not hour:
            write_logs(f"Skip (no hour in name): {name}", date, time_str)
            errors += 1
            continue
        hour_dir = os.path.join(date_folder_path, hour)
        key = (hour, name)
        if key in seen_hour_files:
            write_logs(f"Skip duplicate for hour {hour}: {name}", date, time_str)
            continue
        seen_hour_files.add(key)
        os.makedirs(hour_dir, exist_ok=True)
        dest = os.path.join(hour_dir, name)
        if os.path.exists(dest):
            # Only replace 30- and 60-minute files; never delete 5/15/45 on overwrite.
            iv_existing = _interval_from_basename(name)
            if iv_existing not in ("30", "60"):
                write_logs(f"Skip overwrite (preserve {iv_existing or '?'} min): {name}", date, time_str)
                continue
            try:
                os.remove(dest)
                write_logs(f"Overwrite removed => {dest}", date, time_str)
            except OSError as e:
                write_logs(f"Error removing existing file {dest}: {e}", date, time_str)
                errors += 1
                continue
        try:
            shutil.move(src, dest)
            moved += 1
            write_logs(f"Moved => {hour}/{name}", date, time_str)
        except Exception as e:
            write_logs(f"Error moving {name} to {hour}: {e}", date, time_str)
            errors += 1
    return moved, errors


def _build_hour_id_map(sftp, remote_base: str, date: str, date_plus: str, host: str) -> Dict[str, Tuple[Set[str], Set[str]]]:
    """Build map hour_key -> (ids_cs, ids_ps) from remote listdir. First capture group of
    KPI_FILENAME_PATTERN is checked against dynamically loaded FILEID_CS and FILEID_PS."""
    result: Dict[str, Tuple[Set[str], Set[str]]] = {}
    fileid_cs, fileid_ps = _load_file_ids()
    try:
        files = sftp.listdir(remote_base)
    except Exception:
        return result
    for f in files:
        if not f.lower().endswith(".csv"):
            continue
        m = KPI_FILENAME_PATTERN.match(f)
        if not m:
            continue
        vid = m.group(1)  # first capture group = KPI ID
        if not _id_in_allowed(vid, fileid_cs, fileid_ps):
            continue
        ts_m = re.search(r"_(?:30|60)_(\d{12})_", f)
        if not ts_m:
            continue
        hour_key = ts_m.group(1)[-4:]  # HHMM from YYYYMMDDHHMM
        if hour_key not in result:
            result[hour_key] = (set(), set())
        ids_cs, ids_ps = result[hour_key]
        if vid in fileid_ps:
            ids_ps.add(vid)
        else:
            ids_cs.add(vid)
    return result


def _run_download_impl(path_cs: str, path_ps: str, date: str, date_plus: str, time_str: str,
                       remote_base: str, hours_to_fetch: Optional[List[str]] = None) -> dict:
    """
    Run download: fetch KPI CSVs (CS + PS) via Dynamic ID Discovery, organize into hour folders.
    hours_to_fetch: if provided, only fetch these hours (e.g. ["08","07"]); else all 24 hours.
    Returns dict: ok, status, date, total_expected, recent_downloads, cs: {...}, ps: {...}.
    """
    hrs_to_process = hours_to_fetch if hours_to_fetch is not None else HRS
    recent_downloads: list = []
    cs_downloaded = cs_errors = cs_skipped = 0
    ps_downloaded = ps_errors = ps_skipped = 0
    cs_hourly: Dict[str, int] = {}
    ps_hourly: Dict[str, int] = {}
    cs_errors_list: list = []
    ps_errors_list: list = []
    total_expected = 0

    create_local_directory(path_cs, date, time_str)
    create_local_directory(path_ps, date, time_str)

    for j, h in enumerate(HOSTS):
        source_label = "TX" if j == 0 else "IP"
        source_path = path_cs if source_label == "TX" else path_ps
        transport = None
        sftp = None
        remote_files: List[str] = []
        try:
            transport = paramiko.Transport((HOST_IPS[j], PORT))
            transport.connect(username=USERNAME_SOP, password=PASSWORD_SOP)
            sftp = paramiko.SFTPClient.from_transport(transport)
            remote_files = sftp.listdir(remote_base)
        except Exception as e:
            write_logs(
                f"SFTP connect error for {h} ({HOST_IPS[j]}): {e}.{_sftp_connect_diagnostics(e, transport)}",
                date,
                time_str,
            )
            continue
        finally:
            if sftp:
                sftp.close()
            if transport:
                transport.close()

        # Download all available files from server list (no ID whitelist).
        # Keep only supported KPI CSV naming styles for configured intervals and requested hours.
        files_by_hour: Dict[str, List[str]] = {}
        for fn in remote_files:
            if not fn.lower().endswith(".csv"):
                continue
            low = fn.lower()
            if ("_pmresult_" not in low) and (not low.startswith("pm_ig")):
                continue
            hour_key = extract_hour_from_filename(fn)
            if not hour_key:
                continue
            hr_str = hour_key[:2]
            if hr_str not in hrs_to_process:
                continue
            if not nce_filename_matches_prefixes(fn, source_label):
                continue
            files_by_hour.setdefault(hour_key, []).append(fn)

        for hr_str in HRS:
            if hr_str not in hrs_to_process:
                continue
            current_hr = hr_str
            next_hr = "00" if hr_str == "23" else HRS[int(hr_str) + 1]
            hour_key = current_hr + "00"
            hour_files = files_by_hour.get(hour_key, [])
            total_expected += len(hour_files)

            write_logs(
                f"Start OSS Download {current_hr}-{next_hr} (hour folder {hour_key}) [{source_label}:{len(hour_files)} files] -------------------",
                date,
                time_str,
            )
            write_logs(f"Start {source_label} --------------------------------", date, time_str)
            for name in hour_files:
                folder_hhmm = extract_hour_from_filename(name) or hour_key
                target_dir = os.path.join(source_path, folder_hhmm)
                os.makedirs(target_dir, exist_ok=True)
                remote_file = f"{remote_base}{name}"
                local_file = os.path.join(target_dir, name)
                status, err_type, err_msg = sftp_downloader(
                    remote_file,
                    local_file,
                    HOST_IPS[j],
                    PORT,
                    USERNAME_SOP,
                    PASSWORD_SOP,
                    date,
                    time_str,
                )
                if source_label == "TX":
                    if status is True:
                        cs_downloaded += 1
                        cs_hourly[folder_hhmm] = cs_hourly.get(folder_hhmm, 0) + 1
                        recent_downloads.append({"file": os.path.basename(local_file), "time": datetime.now().isoformat(), "source": "TX"})
                        if len(recent_downloads) > 30:
                            recent_downloads.pop(0)
                    elif status is None:
                        cs_skipped += 1
                    else:
                        if err_type == ERR_FILE_NOT_FOUND:
                            cs_skipped += 1
                        else:
                            cs_errors += 1
                            cs_errors_list.append({"file": os.path.basename(remote_file), "error_type": err_type or ERR_OTHER, "error_msg": err_msg or "", "source": "TX", "hour": folder_hhmm})
                else:
                    if status is True:
                        ps_downloaded += 1
                        ps_hourly[folder_hhmm] = ps_hourly.get(folder_hhmm, 0) + 1
                        recent_downloads.append({"file": os.path.basename(local_file), "time": datetime.now().isoformat(), "source": "IP"})
                        if len(recent_downloads) > 30:
                            recent_downloads.pop(0)
                    elif status is None:
                        ps_skipped += 1
                    else:
                        if err_type == ERR_FILE_NOT_FOUND:
                            ps_skipped += 1
                        else:
                            ps_errors += 1
                            ps_errors_list.append({"file": os.path.basename(remote_file), "error_type": err_type or ERR_OTHER, "error_msg": err_msg or "", "source": "IP", "hour": folder_hhmm})
            write_logs(f"End {source_label} -----------------------------------", date, time_str)
            write_logs(f"End OSS Download {current_hr}-{next_hr} -------------------", date, time_str)

    if total_expected == 0:
        total_expected = len(HOSTS) * len(hrs_to_process) * 50  # fallback for display

    write_logs("Organize CSVs into hour folders (safety cleanup) -------------------", date, time_str)
    moved_cs, err_cs = organize_csvs_into_hour_folders(path_cs, date, time_str)
    moved_ps, err_ps = organize_csvs_into_hour_folders(path_ps, date, time_str)
    write_logs("Organize complete -------------------", date, time_str)

    total_ok = cs_downloaded + ps_downloaded
    total_err = cs_errors + ps_errors
    ok = total_ok > 0 and total_err == 0
    status = "completed" if ok else ("completed_with_errors" if total_ok else "failed")

    return {
        "ok": ok,
        "status": status,
        "date": date,
        "total_expected": total_expected,
        "recent_downloads": recent_downloads[-20:],
        "tx": {
            "downloaded": cs_downloaded,
            "skipped": cs_skipped,
            "errors": cs_errors,
            "hourly": cs_hourly,
            "errors_list": cs_errors_list,
            "moved": moved_cs,
            "organize_errors": err_cs,
        },
        "ip": {
            "downloaded": ps_downloaded,
            "skipped": ps_skipped,
            "errors": ps_errors,
            "hourly": ps_hourly,
            "errors_list": ps_errors_list,
            "moved": moved_ps,
            "organize_errors": err_ps,
        },
        # Backward compatibility for existing dashboard consumers.
        "cs": {
            "downloaded": cs_downloaded,
            "skipped": cs_skipped,
            "errors": cs_errors,
            "hourly": cs_hourly,
            "errors_list": cs_errors_list,
            "moved": moved_cs,
            "organize_errors": err_cs,
        },
        "ps": {
            "downloaded": ps_downloaded,
            "skipped": ps_skipped,
            "errors": ps_errors,
            "hourly": ps_hourly,
            "errors_list": ps_errors_list,
            "moved": moved_ps,
            "organize_errors": err_ps,
        },
    }


# How many hours back to sense (current report hour + previous N-1)
SENSE_HOURS_COUNT = 3  # e.g. at 20:43 with HR=2, report=18:43 → check 18, 17, 16


def get_report_datetime() -> datetime:
    """Same clock as run_download / get_sense_params (DAY, HR offset)."""
    return datetime.now() - timedelta(days=DAY, hours=HR)


def find_local_gap_hours(
    base_dir_cs: str,
    base_dir_ps: str,
    date_yyyymmdd: str,
    max_hour_inclusive: int,
    *,
    min_kpi_csv_per_side: int = 1,
) -> List[str]:
    """
    For report *date* (YYYYMMDD), scan hour folders 0000 … max_hour (inclusive).
    Return hour strings '00'..'23' where CS or PS folder is missing or has fewer than
    min_kpi_csv_per_side HOST03_pmresult*.csv files — i.e. likely not downloaded yet.

    Used to backfill today's hours so we do not rely only on the last SENSE_HOURS_COUNT.
    """
    missing: List[str] = []
    hi = max(0, min(int(max_hour_inclusive), 23))
    for h in range(hi + 1):
        hour_folder = f"{h:02d}00"
        cs_d = os.path.join(base_dir_cs, date_yyyymmdd, hour_folder)
        ps_d = os.path.join(base_dir_ps, date_yyyymmdd, hour_folder)
        cs_n = _count_pmresult_csvs(cs_d, "TX")
        ps_n = _count_pmresult_csvs(ps_d, "IP")
        if cs_n < min_kpi_csv_per_side or ps_n < min_kpi_csv_per_side:
            missing.append(f"{h:02d}")
    return missing


def _count_pmresult_csvs(dir_path: str, source_label: Optional[str] = None) -> int:
    if not os.path.isdir(dir_path):
        return 0
    n = 0
    try:
        for fn in os.listdir(dir_path):
            if not fn.lower().endswith(".csv"):
                continue
            if "pmresult" in fn.lower():
                if source_label and not nce_filename_matches_prefixes(fn, source_label):
                    continue
                n += 1
    except OSError:
        return 0
    return n


def merge_download_hours(sense_hours: List[str], gap_hours: List[str]) -> List[str]:
    """Union of sense window and gap-fill hours, sorted 00→23."""
    return sorted(set(sense_hours or []) | set(gap_hours or []), key=int)


def get_sense_params() -> Tuple[str, str, str, List[str]]:
    """
    Get parameters for proactive sensing: (date, date_plus, remote_base, hours_to_check).
    hours_to_check = [current report hour, hour-1, hour-2, ...] so we catch 18:00 files at 20:43.
    At 20:43 with HR=2: report=18:43 → check ["18","17","16"] (18:00-19:00, 17:00-18:00, 16:00-17:00).
    """
    report_date = datetime.now() - timedelta(days=DAY, hours=HR)
    report_date_plus = datetime.now() - timedelta(days=DAY - 1, hours=HR)
    date = report_date.strftime("%Y%m%d")
    date_plus = report_date_plus.strftime("%Y%m%d")
    remote_base = f"/hfs_public/nbi/text/pfm_output/{date}/"
    # Proactive: current report hour + previous hours (e.g. 18, 17, 16 at 20:43)
    hours_to_check = []
    for i in range(SENSE_HOURS_COUNT):
        h = report_date - timedelta(hours=i)
        hours_to_check.append(h.strftime("%H"))
    return (date, date_plus, remote_base, hours_to_check)


def run_download(
    base_dir_cs: str,
    base_dir_ps: str,
    log_callback: Optional[Callable[[str], None]] = None,
    hours_to_fetch: Optional[List[str]] = None,
) -> dict:
    """
    Download KPI CSV files for the current report date, organize into hour folders.
    hours_to_fetch: if provided, only fetch these hours (e.g. ["08","07"]); else all 24.
    Uses day=0, hr=2 for report_date. Returns status dict for dashboard.
    """
    global _log_callback
    _log_callback = log_callback
    try:
        report_date = datetime.now() - timedelta(days=DAY, hours=HR)
        report_date_plus = datetime.now() - timedelta(days=DAY - 1, hours=HR)
        date = report_date.strftime("%Y%m%d")
        date_plus = report_date_plus.strftime("%Y%m%d")
        time_str = report_date.strftime("%H%M")
        remote_base = f"/hfs_public/nbi/text/pfm_output/{date}/"
        path_cs = os.path.join(base_dir_cs, date)
        path_ps = os.path.join(base_dir_ps, date)
        return _run_download_impl(path_cs, path_ps, date, date_plus, time_str, remote_base, hours_to_fetch)
    finally:
        _log_callback = None


def run_download_for_date(
    base_dir_cs: str,
    base_dir_ps: str,
    date_yyyymmdd: str,
    log_callback: Optional[Callable[[str], None]] = None,
    hours_to_fetch: Optional[List[str]] = None,
) -> dict:
    """
    Download KPI CSV files for a specific calendar date (YYYYMMDD), all hours by default.
    """
    global _log_callback
    _log_callback = log_callback
    try:
        report_dt = datetime.strptime(date_yyyymmdd, "%Y%m%d")
        date = report_dt.strftime("%Y%m%d")
        date_plus = (report_dt + timedelta(days=1)).strftime("%Y%m%d")
        time_str = "0000"
        remote_base = f"/hfs_public/nbi/text/pfm_output/{date}/"
        path_cs = os.path.join(base_dir_cs, date)
        path_ps = os.path.join(base_dir_ps, date)
        return _run_download_impl(path_cs, path_ps, date, date_plus, time_str, remote_base, hours_to_fetch)
    finally:
        _log_callback = None


def run_download_date_range(
    base_dir_cs: str,
    base_dir_ps: str,
    start_yyyymmdd: str,
    end_yyyymmdd: str,
    log_callback: Optional[Callable[[str], None]] = None,
    hours_to_fetch: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Download each day from start through end (inclusive). Returns one result dict per day."""
    start_dt = datetime.strptime(start_yyyymmdd, "%Y%m%d")
    end_dt = datetime.strptime(end_yyyymmdd, "%Y%m%d")
    if start_dt > end_dt:
        raise ValueError(f"Start date {start_yyyymmdd} is after end date {end_yyyymmdd}")

    results: List[Dict[str, Any]] = []
    day = start_dt
    while day <= end_dt:
        date_str = day.strftime("%Y%m%d")
        if log_callback:
            log_callback(f"=== Date range download: {date_str} ===")
        results.append(run_download_for_date(
            base_dir_cs, base_dir_ps, date_str,
            log_callback=log_callback,
            hours_to_fetch=hours_to_fetch,
        ))
        day += timedelta(days=1)
    return results


# ----------------- MAIN (standalone script) -----------------
if __name__ == "__main__":
    base_local_path = os.path.join(os.environ.get("USERPROFILE", ""), "Documents", "U2020 NBI FILES")
    report_date = datetime.now() - timedelta(days=DAY, hours=HR)
    report_date_plus = datetime.now() - timedelta(days=DAY - 1, hours=HR)
    date = report_date.strftime("%Y%m%d")
    date_plus = report_date_plus.strftime("%Y%m%d")
    time_str = report_date.strftime("%H%M")
    remote_base = f"/hfs_public/nbi/text/pfm_output/{date}/"
    path_cs = os.path.join(base_local_path, "CS", date)
    path_ps = os.path.join(base_local_path, "PS", date)
    result = _run_download_impl(path_cs, path_ps, date, date_plus, time_str, remote_base)
    print("Result:", result)

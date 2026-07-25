# Data Issues and Intelligent System Updates

## 1. What the Data Shows (Original vs Automated Import)

| Finding | Original | Automated | Issue |
|--------|----------|-----------|--------|
| Rows | 900 | 1,872 | Different granularity (different objects) |
| Time slots (date+hour) | 15 | 13 | **2 slots missing** in import: **13:00, 14:00** |
| Objects per slot | 60 | 144 | Trunk offices vs trunk groups |
| Rows with IAR < 1% | 48.3% | 83.1% | Many more low-IAR rows in import |
| Mean Incoming Answer Rate | 21.95% | 7.08% | ~15 pp gap (aggregation + granularity) |
| Duplicates | 0 | 0 | None |

---

## 2. Root Causes

### 2.1 Missing 13:00 and 14:00 (main issue)

- **Real-time logic** only processes **hour-1** (previous hour) and only scans **today’s** folder. If the job does not run at 14:00 and 15:00, those hours are never processed.
- **Intelligent scan** backfills from “last imported + 1 hour” using **file-level** tracking. Gaps can persist if the scan range or “last imported” logic misses those hours, or if source files for 13:00/14:00 were not yet present when the scan ran.
- There is **no explicit (date, hour) slot tracking**. We never explicitly “ensure all hours 00–current are imported” or “backfill missing slots.”

### 2.2 Incoming Answer Rate discrepancy

- **Different granularity**: Original = NE + trunk office direction (60/slot); Automated = Object Name / trunk groups (144/slot). Mean IAR over objects is not comparable.
- **More low-IAR rows** in Automated (83% < 1%) pull the mean down.
- **Type risk**: If KPIs are stored as **integer** (e.g. 33.87 → 33), that can bias metrics. Percentages and traffic should be **FLOAT**.

### 2.3 No “skip if slot already imported” check

- We skip only by **file path / file hash**. We do not check “is (date, hour) already imported for this DB?” before adding a file. You asked for a cross-check by time (e.g. 07:00) to avoid duplicate work.

---

## 3. Updates to the Intelligent System

### 3.1 Slot-level backfill (fix missing hours)

- **Add `get_imported_slots(database)`**: From the tracker, get all `(date, hour)` for successfully processed files (using `file_name` and `extract_time_range`).
- **Add `find_missing_slots(database, base_dir, start, end)`**: Expected hourly slots from `start` to `end` minus `get_imported_slots`. Return missing `(date, hour)`.
- **Use missing slots in scan**: For each missing `(date, hour)`, add **all files that cover that slot** (from `get_all_available_files`) and that are not yet processed. Process them so 13:00/14:00 (and any other missing hour) get backfilled.

### 3.2 Real-time: process “last N hours” (configurable)

- **Config** `REALTIME_CATCHUP_HOURS = 3` (or similar).
- For the **today** folder, collect files not only for **hour-1** but for **hour-1, hour-2, …, hour-N**. Process any that are not yet in the tracker. This reduces missed hours when the job does not run every hour.

### 3.3 Pre-import “skip if slot imported” (optional)

- **Config** `SKIP_FILE_IF_SLOT_ALREADY_IMPORTED = True/False`.
- Before adding a file to the process list: compute `(date, hour)` from the file (e.g. end of window). If `SKIP_FILE_IF_SLOT_ALREADY_IMPORTED` and that slot is in `get_imported_slots(database)`, **skip** that file (and log). Otherwise add it as today.
- Use **slot** = (date, hour) derived from the file’s time window. “Already imported” = any successful file for that (date, hour) for that DB.

### 3.4 Store KPIs as FLOAT

- **Force FLOAT** for known KPI columns when creating tables from CSV (e.g. “Incoming Answer Rate”, “Completion Rate”, “Traffic (Erl)”, “Cong (%)”, etc.). Do not use `BIGINT` for these even if CSV has integers.
- Keeps percentages and traffic precise and avoids truncation.

### 3.5 Logging and observability

- Log which **(date, hour)** we attempt, which we **skip** (and reason: “slot already imported” vs “file already processed”), and which we **import**.
- Log **missing slots** found by `find_missing_slots` and **files added** for backfill.

---

## 4. Summary of Code Changes

| Change | Purpose |
|--------|---------|
| `get_imported_slots(database)` | Know which (date, hour) are already imported |
| `find_missing_slots(...)` | Explicit list of missing hours to backfill |
| Use missing slots in `scan_and_process_directory` | Backfill 13:00, 14:00, and any other missing hour |
| `REALTIME_CATCHUP_HOURS` + multi-hour scan for today | Catch up when job misses runs |
| `SKIP_FILE_IF_SLOT_ALREADY_IMPORTED` + slot check | Avoid re-processing same hour (optional) |
| KPI columns → FLOAT in `create_table_from_csv` | No int truncation for rates/traffic |
| Logging (slot-level and backfill) | Easier debugging and reconciliation |

---

## 5. Implemented Updates (in `app.py`)

- **`REALTIME_CATCHUP_HOURS`** (default 3): Real-time scan processes hour-1, hour-2, … hour-N from today’s folder. Reduces missed hours when the job doesn’t run every hour.
- **`SKIP_FILE_IF_SLOT_ALREADY_IMPORTED`** (default False): Optional skip of a file when its (date, hour) is already successfully imported for that DB.
- **`get_imported_slots(database)`**: Returns `(date, hour)` slots already imported (from tracker + `extract_time_range` on `file_name`).
- **`find_missing_slots(database, start, end)`**: Expected hourly slots in range minus imported slots. Used for explicit backfill.
- **Slot-level backfill**: When intelligent scan is on, we run `find_missing_slots`, then add any available file that covers a missing slot (and isn’t already processed or skipped-by-slot).
- **KPI → FLOAT**: `KPI_FLOAT_PATTERNS` and `infer_sql_type(series, column_name)` force FLOAT for known KPI columns (rates, traffic, etc.) in `create_table_from_csv`.
- **`get_scan_range`**: Shared scan window for `find_missing_files` and missing-slots backfill.

## 6. How to run comparison and APIs

- **Comparison report**: `python data/compare_original_vs_automated.py` → `data/comparison_report/comparison_report.txt`
- **Reconciliation API**: `GET /api/reconciliation` when the app is running.

# Discrepancy Analysis & Resilient Import Design

## 1. Summary of Comparison (Original vs Automated Import)

Comparison uses `data/Original.xlsx` (normal queried) and `data/Automated Import.xlsx` (import tool output).  
Run: `python data/compare_original_vs_automated.py` — report is written to `data/comparison_report/comparison_report.txt`.

### 1.1 Findings


| Metric                          | Original   | Automated | Note                                                 |
| ------------------------------- | ---------- | --------- | ---------------------------------------------------- |
| Row count                       | 900        | 1,872     | Automated has more rows (different granularity)      |
| Distinct (date, time)           | 15         | 13        | **2 time slots missing** in Automated (13:00, 14:00) |
| Objects per (date, time)        | 60         | 144       | Automated uses finer granularity (trunk groups)      |
| Rows with IAR &lt; 1%           | 48.3%      | **83.1%** | Many more low-IAR rows in Automated                  |
| Mean IAR over common slots      | **21.95%** | **7.08%** | ~15 pp gap                                           |
| Duplicates (date, time, object) | 0          | 0         | None detected                                        |


- **Incoming Answer Rate** is systematically lower in Automated when aggregating by (date, time) **mean** across objects. The gap is largely explained by:
  1. **Different granularity**: Original = NE + integrated trunk office direction (60 objects/slot); Automated = Object Name / trunk groups (144 objects/slot).
  2. **More low-IAR objects in Automated**: 83% of Automated rows have IAR &lt; 1% vs 48% in Original. Taking a simple **mean** across objects pulls Automated IAR down.
- **Missing data**: Time slots **13:00** and **14:00** exist only in Original → import missed those windows (files not processed or not present in CSV source).
- **Schema**: Different entity columns (Start / NE Name / direction vs Result / Object Name) and extra KPI columns in Automated. Ensure consistency when comparing or reconciling.

---

## 2. Root Causes of Discrepancy

1. **Different granularity & population**
  Original and Automated use different “objects” (trunk office vs trunk group). Even for the same time, we are not comparing like-for-like. Aggregations (e.g. mean IAR) will differ.
2. **Missing time slots**
  Some (date, time) exist only in Original. Cause: files for 13:00 and 14:00 either not produced, not picked up by the import, or skipped (e.g. tracking logic).
3. **Aggregation method**
  Comparing **mean IAR across objects** amplifies the effect of many low-IAR objects in Automated. Alternative: use **answered / total calls** (or traffic‑weighted metrics) if available, and align definitions between Original and Import.
4. **Type coercion**
  If KPIs are stored or exported as integers (e.g. 33.87 → 33), Imcoming Answer Rate and other percentages can be biased. Store and exchange as **float**.
5. **Pre-import checks**
  Without a robust “is this time window already imported?” check (and optional skip), we risk gaps or inconsistent reprocessing.
6. **Source alignment**
  Original = normal queried source; Automated = import tool output. Ensure both refer to the same logical source (same DB, same export pipeline) when reconciling.

---

## 3. Resilient, Intelligent Import Design

### 3.1 Staging + History (MERGE)

- **Staging tables**: Ingest CSVs “as landed” (raw). Add `batch_id`, `source_file`, `loaded_at`, `time_window_start`, `time_window_end`.
- **History tables**: Clean, deduplicated store. Primary key e.g. `(date, time, object_id)` or `(time_window_start, time_window_end, object_id)`.
- **Merge step**: For each batch, `MERGE` staging → history:
  - `WHEN MATCHED` → `UPDATE`
  - `WHEN NOT MATCHED` → `INSERT`
- **Idempotency**: Re-running the same file does not create duplicates; fixes partial loads.

### 3.2 Type Consistency

- Store all KPI columns (Incoming Answer Rate, completion rates, traffic, etc.) as **FLOAT** in the DB.
- On CSV read, explicitly cast these to `float` before insert. Never store percentages as `int` if decimals matter.

### 3.3 Pre-Import Check (Time Window + Optional Skip)

- Before processing a file (e.g. 07:00 CSV):
  - Compute `file_hash` (content or size+mtime).
  - Check `import_log` for same `(time_window_start, time_window_end, source)`.
- If **same file** (same hash) already processed → **skip** (or just log).
- If **same window, different file** → treat as reprocess: run **MERGE** (idempotent). Optionally require approval or flag for review.

### 3.4 Import Log

- Table: `batch_id`, `file_name`, `file_hash`, `source`, `time_window_start`, `time_window_end`, `rows_staged`, `rows_inserted`, `rows_updated`, `rows_rejected`, `status`, `error_message`, `started_at`, `finished_at`.
- Use for audit, reprocessing decisions, and reconciliation.

### 3.5 Duplicate Detection

- **Row-level**: `row_hash` over normalized row content + `UNIQUE` constraint (or index) to prevent duplicate rows.
- **Batch-level**: Pre-import check above avoids reprocessing the same file unnecessarily.
- **Logical**: Detect duplicate `(date, time, object)` in **source** CSVs; log and optionally exclude before insert.

### 3.6 Reconciliation Job

- **Inputs**: “Normal” queried data (Original-like) vs **history** (imported) for the same time range.
- **Metrics**: e.g. Incoming Answer Rate, completion rates, traffic — **using the same aggregation and granularity** (or clearly defined mapping).
- **Actions**:
  - Compare aggregates by (date, time) [and optionally by object if aligned].
  - Flag **missing time slots** (in Original but not in History).
  - Flag **|diff| > threshold** (e.g. IAR difference &gt; 1–2% once granularity is aligned).
- **Output**: Report + alerts. Optionally trigger **re-import** for flagged windows.

### 3.7 Anomaly Checks (Optional)

- Rule-based or simple ML on **KPI deltas** and **missing slots**:
  - e.g. IAR drop &gt; X% vs previous period, or sudden change in object counts.
- Use to **alert** or **auto-flag** batches for review; do not use for core deduplication or correctness.

---

## 4. Practical Next Steps

1. **Align granularity**
  Decide whether reconciliation is at (date, time) only, or (date, time, object). If objects differ (trunk office vs trunk group), define mapping or aggregate to a common level.
2. **Fix missing slots**
  Track why 13:00 and 14:00 are missing in Automated. Ensure import scans the correct paths, time windows, and that those CSVs exist and are processed.
3. **Implement staging + MERGE**
  Add staging tables, history tables with clear keys, and a MERGE-based load. Keep `row_hash` and unique constraint.
4. **Add reconciliation script**
  Use `data/compare_original_vs_automated.py` as a template. Run periodically (e.g. daily) comparing “normal” export vs “imported” export; log discrepancies and missing slots.
5. **Dashboard**
  Surface reconciliation results (missing slots, IAR deltas, failed/suspect batches) in the existing React dashboard. Backend: Python APIs that return comparison summaries and recent batches.

---

## 5. How to Run

- **CLI report**: `python data/compare_original_vs_automated.py` — writes `data/comparison_report/comparison_report.txt`.
- **Reconciliation API**: Start the app (`python app.py` or via your run script). Then `GET http://localhost:5000/api/reconciliation` returns a JSON summary (row counts, missing slots, IAR discrepancies, etc.) for the dashboard.

## 6. References

- `data/compare_original_vs_automated.py` — comparison script and `get_reconciliation_summary()`.
- `data/comparison_report/comparison_report.txt` — latest report.
- `app.py` — import pipeline, tracking table, dashboard, `/api/reconciliation`.


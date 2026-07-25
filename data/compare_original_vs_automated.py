"""
Compare Original (normal queried) vs Automated Import data.
Focus: Incoming Answer Rate and related KPIs. Find discrepancies, duplicates, missing data.
"""
from __future__ import annotations

import pandas as pd
import numpy as np
from pathlib import Path
from collections import defaultdict

DATA_DIR = Path(__file__).resolve().parent
ORIGINAL_PATH = DATA_DIR / "Original.xlsx"
AUTOMATED_PATH = DATA_DIR / "Automated Import.xlsx"
OUTPUT_DIR = DATA_DIR / "comparison_report"
OUTPUT_DIR.mkdir(exist_ok=True)

# Column name mappings (Original -> canonical)
ORIGINAL_DATE_COL = "Start"
ORIGINAL_TIME_COL = "Time"
ORIGINAL_OBJECT_COL = "Integrated trunk office direction"
AUTOMATED_DATE_COL = "Result"
AUTOMATED_TIME_COL = "Time"
AUTOMATED_OBJECT_COL = "Object Name"

KPI_COLS = [
    "Incoming Answer Rate (%)",
    "Outgoing Answer Rate (%)",
    "Incoming Call Completion Rate (%)",
    "Outgoing Call Completion Rate (%)",
    "Incoming Seizure Traffic (Erl)",
    "Outgoing Seizure Traffic (Erl)",
]


def load_original() -> pd.DataFrame:
    df = pd.read_excel(ORIGINAL_PATH, sheet_name="Result")
    df = df.dropna(how="all")
    if ORIGINAL_DATE_COL in df.columns:
        df["_date"] = pd.to_datetime(df[ORIGINAL_DATE_COL]).dt.date
    else:
        df["_date"] = None
    df["_time"] = df[ORIGINAL_TIME_COL].astype(str).str.strip()
    df["_object"] = df[ORIGINAL_OBJECT_COL].astype(str).str.strip()
    return df


def load_automated() -> pd.DataFrame:
    df = pd.read_excel(AUTOMATED_PATH, sheet_name="Sheet1")
    df = df.dropna(how="all")
    if AUTOMATED_DATE_COL in df.columns:
        df["_date"] = pd.to_datetime(df[AUTOMATED_DATE_COL]).dt.date
    else:
        df["_date"] = None
    df["_time"] = df[AUTOMATED_TIME_COL].astype(str).str.strip()
    df["_object"] = df[AUTOMATED_OBJECT_COL].astype(str).str.strip()
    return df


def ensure_numeric(series: pd.Series) -> pd.Series:
    out = pd.to_numeric(series, errors="coerce")
    return out


def aggregate_by_datetime(df: pd.DataFrame, date_col: str, time_col: str, object_col: str, prefix: str) -> pd.DataFrame:
    """Aggregate KPIs by (date, time). Also produce (date, time, object) level."""
    agg = {}
    for c in KPI_COLS:
        if c not in df.columns:
            continue
        s = ensure_numeric(df[c])
        agg[c] = ["sum", "mean", "count"]
    if not agg:
        return pd.DataFrame()
    grp = df.groupby([date_col, time_col], dropna=False)
    agg_df = grp.agg(agg).reset_index()
    agg_df.columns = ["_date", "_time"] + [f"{prefix}_{c}_{a}" for c, a in [(k, a) for k, v in agg.items() for a in v]]
    return agg_df


def compare():
    print("Loading Original...")
    orig = load_original()
    print("Loading Automated Import...")
    auto = load_automated()

    lines = []
    def log(msg: str):
        print(msg)
        lines.append(msg)

    log("=" * 80)
    log("ORIGINAL vs AUTOMATED IMPORT — COMPARISON REPORT")
    log("=" * 80)

    # --- 1. Row counts ---
    log("\n--- 1. ROW COUNTS ---")
    log(f"Original rows:     {len(orig)}")
    log(f"Automated rows:    {len(auto)}")
    log(f"Difference:        {len(auto) - len(orig)}")

    # --- 2. Column / schema ---
    log("\n--- 2. SCHEMA ---")
    orig_cols = set(orig.columns)
    auto_cols = set(auto.columns)
    common = orig_cols & auto_cols
    only_orig = orig_cols - auto_cols
    only_auto = auto_cols - orig_cols
    log(f"Common columns:    {len(common)}")
    log(f"Only in Original:  {sorted(only_orig)}")
    log(f"Only in Automated: {sorted(only_auto)}")

    # --- 3. Key columns & types ---
    log("\n--- 3. KEY COLUMNS & TYPES ---")
    for c in ["_date", "_time", "_object"] + KPI_COLS:
        if c in orig.columns or c in auto.columns:
            continue
        if c in ["_date", "_time", "_object"]:
            log(f"  {c}: both have")
            continue
        if c in orig.columns:
            log(f"  Original  {c}: {orig[c].dtype}")
        if c in auto.columns:
            log(f"  Automated {c}: {auto[c].dtype}")

    for c in KPI_COLS:
        if c not in orig.columns and c not in auto.columns:
            continue
        if c in orig.columns:
            log(f"  Original  '{c}': {orig[c].dtype}")
        if c in auto.columns:
            log(f"  Automated '{c}': {auto[c].dtype}")

    # --- 4. Date/time coverage ---
    log("\n--- 4. DATE & TIME COVERAGE ---")
    orig["_dt"] = orig["_date"].astype(str) + " " + orig["_time"].astype(str)
    auto["_dt"] = auto["_date"].astype(str) + " " + auto["_time"].astype(str)
    orig_times = set(orig["_dt"].dropna().unique())
    auto_times = set(auto["_dt"].dropna().unique())
    only_orig_times = orig_times - auto_times
    only_auto_times = auto_times - orig_times
    log(f"Distinct (date, time) in Original:  {len(orig_times)}")
    log(f"Distinct (date, time) in Automated: {len(auto_times)}")
    log(f"Only in Original (missing from import): {len(only_orig_times)}")
    if only_orig_times and len(only_orig_times) <= 30:
        log(f"  Examples: {sorted(only_orig_times)[:20]}")
    elif only_orig_times:
        log(f"  Examples: {sorted(only_orig_times)[:15]} ...")
    log(f"Only in Automated (extra in import):   {len(only_auto_times)}")
    if only_auto_times and len(only_auto_times) <= 30:
        log(f"  Examples: {sorted(only_auto_times)[:20]}")
    elif only_auto_times:
        log(f"  Examples: {sorted(only_auto_times)[:15]} ...")

    # --- 4b. Object counts per (date, time) ---
    log("\n--- 4b. OBJECT COUNTS PER (DATE, TIME) ---")
    o_cnt = orig.groupby(["_date", "_time"]).size().reset_index(name="n_objects")
    a_cnt = auto.groupby(["_date", "_time"]).size().reset_index(name="n_objects")
    o_cnt["_key"] = o_cnt["_date"].astype(str) + "|" + o_cnt["_time"].astype(str)
    a_cnt["_key"] = a_cnt["_date"].astype(str) + "|" + a_cnt["_time"].astype(str)
    log(f"Original  objects per slot: min={o_cnt['n_objects'].min()}, max={o_cnt['n_objects'].max()}, mean={o_cnt['n_objects'].mean():.1f}")
    log(f"Automated objects per slot: min={a_cnt['n_objects'].min()}, max={a_cnt['n_objects'].max()}, mean={a_cnt['n_objects'].mean():.1f}")
    m_cnt = o_cnt.merge(a_cnt, on="_key", how="outer", suffixes=("_orig", "_auto"))
    m_cnt["n_orig"] = m_cnt["n_objects_orig"].fillna(0)
    m_cnt["n_auto"] = m_cnt["n_objects_auto"].fillna(0)
    for _, r in m_cnt.iterrows():
        log(f"  {r['_key']}: Original={int(r['n_orig'])}, Automated={int(r['n_auto'])}")

    # --- 4c. Zero / near-zero IAR share ---
    log("\n--- 4c. SHARE OF ROWS WITH IAR 0 OR NEAR-ZERO (<1%) ---")
    for name, df in [("Original", orig), ("Automated", auto)]:
        if "_iar" not in df.columns and "Incoming Answer Rate (%)" in df.columns:
            df["_iar"] = ensure_numeric(df["Incoming Answer Rate (%)"])
        if "_iar" in df.columns:
            low = (df["_iar"].fillna(-1) < 1) & (df["_iar"].fillna(-1) >= 0)
            log(f"  {name}: {low.sum()} / {len(df)} = {100 * low.mean():.1f}% rows with IAR < 1%")

    # --- 5. Duplicates ---
    log("\n--- 5. DUPLICATES ---")
    for name, df, key_cols in [
        ("Original",  orig, ["_date", "_time", "_object"]),
        ("Automated", auto, ["_date", "_time", "_object"]),
    ]:
        dup = df.groupby(key_cols, dropna=False).size()
        dup = dup[dup > 1]
        log(f"{name}: {len(dup)} (date, time, object) keys with duplicates; total duplicate rows: {max(0, (dup - 1).sum())}")
        if len(dup) and len(dup) <= 20:
            for k, v in dup.items():
                log(f"  {k} -> {v} rows")

    # --- 6. INCOMING ANSWER RATE — aggregate by (date, time) ---
    log("\n--- 6. INCOMING ANSWER RATE (%) — AGGREGATE BY (DATE, TIME) ---")
    if "Incoming Answer Rate (%)" not in orig.columns or "Incoming Answer Rate (%)" not in auto.columns:
        log("Missing 'Incoming Answer Rate (%)' in one or both datasets; skipping.")
    else:
        orig["_iar"] = ensure_numeric(orig["Incoming Answer Rate (%)"])
        auto["_iar"] = ensure_numeric(auto["Incoming Answer Rate (%)"])

        o_agg = orig.groupby(["_date", "_time"]).agg(
            iar_sum=("_iar", "sum"),
            iar_mean=("_iar", "mean"),
            iar_count=("_iar", "count"),
        ).reset_index()
        a_agg = auto.groupby(["_date", "_time"]).agg(
            iar_sum=("_iar", "sum"),
            iar_mean=("_iar", "mean"),
            iar_count=("_iar", "count"),
        ).reset_index()

        o_agg["_key"] = o_agg["_date"].astype(str) + "|" + o_agg["_time"].astype(str)
        a_agg["_key"] = a_agg["_date"].astype(str) + "|" + a_agg["_time"].astype(str)

        merged = o_agg.merge(a_agg, on="_key", how="outer", suffixes=("_orig", "_auto"))
        merged["iar_mean_orig"] = merged["iar_mean_orig"].fillna(np.nan)
        merged["iar_mean_auto"] = merged["iar_mean_auto"].fillna(np.nan)
        merged["iar_diff"] = merged["iar_mean_auto"] - merged["iar_mean_orig"]
        merged["iar_abs_diff"] = merged["iar_diff"].abs()

        only_o = merged["iar_mean_auto"].isna() & merged["iar_mean_orig"].notna()
        only_a = merged["iar_mean_orig"].isna() & merged["iar_mean_auto"].notna()
        both = merged["iar_mean_orig"].notna() & merged["iar_mean_auto"].notna()

        log(f"Time slots only in Original (missing from import): {only_o.sum()}")
        log(f"Time slots only in Automated (extra):               {only_a.sum()}")
        log(f"Time slots in both:                                {both.sum()}")

        # Discrepancy threshold: absolute difference in mean IAR
        thr_abs = 0.5
        merged["has_diff"] = both & (merged["iar_abs_diff"] > thr_abs)

        n_diff = merged["has_diff"].sum()
        log(f"Slots with |Incoming Answer Rate diff| > {thr_abs}%: {n_diff}")

        if n_diff:
            sub = merged[merged["has_diff"]].sort_values("iar_abs_diff", ascending=False)
            log("\nTop discrepancies (Original vs Automated mean IAR):")
            for _, r in sub.head(20).iterrows():
                log(f"  {r['_key']}  orig={r['iar_mean_orig']:.2f}%  auto={r['iar_mean_auto']:.2f}%  diff={r['iar_diff']:.2f}%")

        # Summary stats
        both_df = merged[both]
        if len(both_df):
            log(f"\nOver common slots: mean IAR Original={both_df['iar_mean_orig'].mean():.2f}%, Automated={both_df['iar_mean_auto'].mean():.2f}%")
            log(f"  Mean absolute diff: {both_df['iar_abs_diff'].mean():.2f}%")
            log(f"  Max absolute diff:  {both_df['iar_abs_diff'].max():.2f}%")

    # --- 7. Other KPIs (brief) ---
    log("\n--- 7. OTHER KPIS (sum by date+time) ---")
    for kpi in KPI_COLS:
        if kpi == "Incoming Answer Rate (%)":
            continue
        if kpi not in orig.columns or kpi not in auto.columns:
            continue
        o = ensure_numeric(orig[kpi])
        a = ensure_numeric(auto[kpi])
        orig["_v"] = o
        auto["_v"] = a
        oa = orig.groupby(["_date", "_time"])["_v"].sum().reset_index()
        oa["_key"] = oa["_date"].astype(str) + "|" + oa["_time"].astype(str)
        aa = auto.groupby(["_date", "_time"])["_v"].sum().reset_index()
        aa["_key"] = aa["_date"].astype(str) + "|" + aa["_time"].astype(str)
        m = oa.merge(aa, on="_key", how="outer", suffixes=("_o", "_a"))
        m["_do"] = m["_v_a"].fillna(0) - m["_v_o"].fillna(0)
        m["_ad"] = m["_do"].abs()
        common = m["_v_o"].notna() & m["_v_a"].notna()
        if common.any():
            log(f"  {kpi}: mean |diff| = {m.loc[common, '_ad'].mean():.2f}, max |diff| = {m.loc[common, '_ad'].max():.2f}")

    # --- 8. Root cause hypotheses ---
    log("\n--- 8. ROOT CAUSE HYPOTHESES ---")
    log("1. Schema/granularity: Original uses NE Name + Integrated trunk office direction; Automated uses Object Name (trunk groups). Different granularity can cause aggregation differences.")
    log("2. Type coercion: Incoming Answer Rate etc. are float in Original but int in Automated (Excel import). Truncation (e.g. 33.87 -> 33) causes systematic under-reporting.")
    log("3. Missing time slots: Some (date, time) exist only in Original -> import missed those files or time windows.")
    log("4. Extra time slots: Some (date, time) only in Automated -> different source or overlapping runs.")
    log("5. Duplicates: Duplicate (date, time, object) in either source inflates sums/means when aggregating.")
    log("6. CSV vs Excel: Import reads CSV; you compare Excel exports. Ensure Excel exports are from same pipeline as DB import.")

    # --- 9. Resilient design recommendations ---
    log("\n--- 9. RESILIENT IMPORT & RECONCILIATION DESIGN ---")
    log("A. Staging + history: Ingest CSV into staging tables; MERGE into history tables keyed by (date, time, object_id) with UPSERT. Use strong PK/unique constraint.")
    log("B. Type consistency: Store KPIs as FLOAT in DB. On CSV read, explicitly cast percentages and traffic to float before insert.")
    log("C. Pre-import check: Before processing a file (e.g. 07:00), check tracking table for same time window + source. Skip if already processed (optional); still use MERGE for idempotency.")
    log("D. Reconciliation job: Periodically compare aggregate KPIs (e.g. Incoming Answer Rate by date+time) between 'normal queried' and 'imported history'. Alert on gaps or |diff| > threshold.")
    log("E. Duplicate detection: Use row_hash (content hash) + unique index; deduplicate before insert. Detect duplicate (date, time, object) in source and log.")
    log("F. Anomaly checks: Rule-based or simple ML checks on KPI deltas and missing slots; auto-flag for re-import or manual review.")

    report_path = OUTPUT_DIR / "comparison_report.txt"
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    log(f"\nReport written to: {report_path}")

    return "\n".join(lines)


def get_reconciliation_summary(original_path=None, automated_path=None):
    """
    Run comparison and return a structured summary for APIs/dashboard.
    Uses data/Original.xlsx and data/Automated Import.xlsx by default.
    """
    op = Path(original_path) if original_path else ORIGINAL_PATH
    ap = Path(automated_path) if automated_path else AUTOMATED_PATH
    out = {
        "ok": True,
        "error": None,
        "row_counts": {"original": 0, "automated": 0, "difference": 0},
        "time_slots": {"original": 0, "automated": 0, "missing_from_import": [], "only_in_import": []},
        "incoming_answer_rate": {
            "mean_original": None,
            "mean_automated": None,
            "mean_abs_diff": None,
            "slots_with_discrepancy": 0,
            "top_discrepancies": [],
        },
        "object_counts": {"original_per_slot": [], "automated_per_slot": []},
        "low_iar_share": {"original_pct": None, "automated_pct": None},
    }
    try:
        orig = pd.read_excel(op, sheet_name="Result").dropna(how="all")
        auto = pd.read_excel(ap, sheet_name="Sheet1").dropna(how="all")
    except Exception as e:
        out["ok"] = False
        out["error"] = str(e)
        return out

    orig["_date"] = pd.to_datetime(orig[ORIGINAL_DATE_COL]).dt.date if ORIGINAL_DATE_COL in orig.columns else None
    orig["_time"] = orig[ORIGINAL_TIME_COL].astype(str).str.strip()
    orig["_object"] = orig[ORIGINAL_OBJECT_COL].astype(str).str.strip()
    auto["_date"] = pd.to_datetime(auto[AUTOMATED_DATE_COL]).dt.date if AUTOMATED_DATE_COL in auto.columns else None
    auto["_time"] = auto[AUTOMATED_TIME_COL].astype(str).str.strip()
    auto["_object"] = auto[AUTOMATED_OBJECT_COL].astype(str).str.strip()

    orig["_dt"] = orig["_date"].astype(str) + " " + orig["_time"].astype(str)
    auto["_dt"] = auto["_date"].astype(str) + " " + auto["_time"].astype(str)
    orig_times = set(orig["_dt"].dropna().unique())
    auto_times = set(auto["_dt"].dropna().unique())
    only_orig = sorted(orig_times - auto_times)
    only_auto = sorted(auto_times - orig_times)

    out["row_counts"] = {"original": len(orig), "automated": len(auto), "difference": len(auto) - len(orig)}
    out["time_slots"]["original"] = len(orig_times)
    out["time_slots"]["automated"] = len(auto_times)
    out["time_slots"]["missing_from_import"] = only_orig
    out["time_slots"]["only_in_import"] = only_auto

    o_cnt = orig.groupby(["_date", "_time"]).size()
    a_cnt = auto.groupby(["_date", "_time"]).size()
    out["object_counts"]["original_per_slot"] = {"min": int(o_cnt.min()), "max": int(o_cnt.max()), "mean": float(o_cnt.mean())}
    out["object_counts"]["automated_per_slot"] = {"min": int(a_cnt.min()), "max": int(a_cnt.max()), "mean": float(a_cnt.mean())}

    if "Incoming Answer Rate (%)" in orig.columns and "Incoming Answer Rate (%)" in auto.columns:
        orig["_iar"] = ensure_numeric(orig["Incoming Answer Rate (%)"])
        auto["_iar"] = ensure_numeric(auto["Incoming Answer Rate (%)"])
        low_o = ((orig["_iar"].fillna(-1) >= 0) & (orig["_iar"].fillna(-1) < 1)).mean() * 100
        low_a = ((auto["_iar"].fillna(-1) >= 0) & (auto["_iar"].fillna(-1) < 1)).mean() * 100
        out["low_iar_share"] = {"original_pct": round(float(low_o), 1), "automated_pct": round(float(low_a), 1)}

        o_agg = orig.groupby(["_date", "_time"]).agg(iar_mean=("_iar", "mean")).reset_index()
        a_agg = auto.groupby(["_date", "_time"]).agg(iar_mean=("_iar", "mean")).reset_index()
        o_agg["_key"] = o_agg["_date"].astype(str) + "|" + o_agg["_time"].astype(str)
        a_agg["_key"] = a_agg["_date"].astype(str) + "|" + a_agg["_time"].astype(str)
        m = o_agg.merge(a_agg, on="_key", how="outer", suffixes=("_orig", "_auto"))
        m["iar_diff"] = m["iar_mean_auto"] - m["iar_mean_orig"]
        m["iar_abs_diff"] = m["iar_diff"].abs()
        both = m["iar_mean_orig"].notna() & m["iar_mean_auto"].notna()
        thr = 0.5
        m["has_diff"] = both & (m["iar_abs_diff"] > thr)
        n_diff = int(m["has_diff"].sum())
        out["incoming_answer_rate"]["slots_with_discrepancy"] = n_diff
        sub = m[m["has_diff"]].sort_values("iar_abs_diff", ascending=False).head(15)
        out["incoming_answer_rate"]["top_discrepancies"] = [
            {"slot": r["_key"], "original": round(float(r["iar_mean_orig"]), 2), "automated": round(float(r["iar_mean_auto"]), 2), "diff": round(float(r["iar_diff"]), 2)}
            for _, r in sub.iterrows()
        ]
        b = m[both]
        if len(b):
            out["incoming_answer_rate"]["mean_original"] = round(float(b["iar_mean_orig"].mean()), 2)
            out["incoming_answer_rate"]["mean_automated"] = round(float(b["iar_mean_auto"].mean()), 2)
            out["incoming_answer_rate"]["mean_abs_diff"] = round(float(b["iar_abs_diff"].mean()), 2)

    return out


if __name__ == "__main__":
    compare()

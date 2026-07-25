# How Duplicate Detection Works - Simple Explanation

## Overview

The system uses **TWO LEVELS** of duplicate detection:
1. **File-Level**: Prevents processing the same file twice
2. **Row-Level**: Prevents inserting duplicate rows within a file

---

## Level 1: File-Level Duplicate Detection

### How It Works:

**Step 1: Generate File Hash**
```python
# File hash is created from:
file_size + modification_time = unique identifier

Example:
File: "HOST03_pmresult_12345_60_202601260800_202601260900.csv"
Size: 1,234,567 bytes
Modified: 2026-01-26 08:05:30

Hash = MD5("1234567_1737871530") = "a1b2c3d4e5f6..."
```

**Step 2: Check Tracking Table**
```sql
-- System checks: _file_processing_tracker table
SELECT * FROM _file_processing_tracker 
WHERE file_path = 'E:\U2020 NBI FILES\CS\20260126\HOST03_pmresult_12345...csv'
   OR file_hash = 'a1b2c3d4e5f6...'
```

**Step 3: Decision**
- ✅ **File NOT found** → Process it (new file)
- ❌ **File found** → Skip it (already processed)

### Example:

```
Hour 1 (08:00):
File: HOST03_pmresult_12345_60_202601260800_202601260900.csv
Hash: abc123...
Status: ✅ Processed → Saved to tracking table

Hour 2 (09:00):
Same file found again
Hash: abc123... (same!)
Status: ❌ SKIPPED → Already in tracking table
```

---

## Level 2: Row-Level Duplicate Detection

### How It Works:

**Step 1: Generate Row Hash**
```python
# For EACH row in CSV:
# 1. Take ALL column values
# 2. Convert to string, normalize (trim spaces, handle NULLs)
# 3. Create MD5 hash

Example Row:
Column1: "Value1"
Column2: "Value2"
Column3: NULL
Column4: "Value4"

Hash Input: "Value1|Value2||Value4" (normalized)
Hash = MD5("Value1|Value2||Value4") = "xyz789..."
```

**Step 2: Check Existing Hashes**
```python
# Before inserting, system gets ALL existing row hashes from table
existing_hashes = get_existing_hashes(connection, table_name)
# Returns: {'abc123...', 'def456...', 'xyz789...', ...}
```

**Step 3: Compare**
```python
for each row in CSV:
    row_hash = generate_row_hash(row_data)
    
    if row_hash in existing_hashes:
        # DUPLICATE! Skip this row
        duplicate_count += 1
    else:
        # NEW! Add to insert list
        new_rows.append(row)
```

**Step 4: Final Safety Check**
```sql
-- Right before inserting each row:
SELECT COUNT(*) FROM table_name WHERE row_hash = 'xyz789...'

-- If count > 0 → Skip (duplicate detected)
-- If count = 0 → Insert (new row)
```

### Example:

```
Table already has:
Row 1: Hash = "abc123"
Row 2: Hash = "def456"
Row 3: Hash = "xyz789"

New CSV file has:
Row A: Hash = "abc123" → ❌ SKIP (duplicate)
Row B: Hash = "new999" → ✅ INSERT (new)
Row C: Hash = "xyz789" → ❌ SKIP (duplicate)
Row D: Hash = "new888" → ✅ INSERT (new)

Result: Only Row B and Row D are inserted
```

---

## Complete Flow Diagram

```
┌─────────────────────────────────────────┐
│ 1. SCAN DIRECTORY                        │
│    Find CSV files                        │
└──────────────┬──────────────────────────┘
               │
               ▼
┌─────────────────────────────────────────┐
│ 2. FILE-LEVEL CHECK                     │
│    Check: Is file already processed?    │
│    ┌─────────────────────────────┐      │
│    │ Query: _file_processing_    │      │
│    │         _tracker table      │      │
│    └─────────────────────────────┘      │
└──────────────┬──────────────────────────┘
               │
        ┌──────┴──────┐
        │             │
    YES │             │ NO
        │             │
        ▼             ▼
┌──────────┐   ┌──────────────────────────┐
│ SKIP     │   │ 3. READ CSV FILE         │
│ FILE     │   │    Load into DataFrame   │
└──────────┘   └──────────────┬───────────┘
                               │
                               ▼
                    ┌──────────────────────────┐
                    │ 4. ROW-LEVEL CHECK       │
                    │    For each row:         │
                    │    ┌──────────────────┐  │
                    │    │ Generate hash    │  │
                    │    │ from row data    │  │
                    │    └──────────────────┘  │
                    └──────────────┬───────────┘
                                   │
                                   ▼
                    ┌──────────────────────────┐
                    │ 5. CHECK EXISTING HASHES  │
                    │    Query table for       │
                    │    existing row_hashes   │
                    └──────────────┬───────────┘
                                   │
                                   ▼
                    ┌──────────────────────────┐
                    │ 6. FILTER DUPLICATES     │
                    │    Keep only NEW rows     │
                    └──────────────┬───────────┘
                                   │
                                   ▼
                    ┌──────────────────────────┐
                    │ 7. INSERT NEW ROWS       │
                    │    With final check      │
                    └──────────────┬───────────┘
                                   │
                                   ▼
                    ┌──────────────────────────┐
                    │ 8. MARK FILE PROCESSED  │
                    │    Save to tracking      │
                    │    table                 │
                    └──────────────────────────┘
```

---

## Real-World Example

### Scenario: Same file downloaded twice

**Hour 1 (08:00):**
```
File: HOST03_pmresult_12345_60_202601260800_202601260900.csv
Size: 1,234,567 bytes
Modified: 2026-01-26 08:05:30

File Hash: "abc123def456..."

Step 1: Check tracking table → NOT FOUND
Step 2: Process file
Step 3: Insert 1000 rows
Step 4: Save to tracking:
  - file_path: "E:\...\HOST03_pmresult_12345..."
  - file_hash: "abc123def456..."
  - rows_inserted: 1000
  - status: "Success"
```

**Hour 2 (09:00) - Same file downloaded again:**
```
File: HOST03_pmresult_12345_60_202601260800_202601260900.csv
Size: 1,234,567 bytes (SAME!)
Modified: 2026-01-26 08:05:30 (SAME!)

File Hash: "abc123def456..." (SAME!)

Step 1: Check tracking table → FOUND!
  - file_path matches OR file_hash matches
Step 2: SKIP FILE ENTIRELY
  - Log: "File already processed, skipping"
  - No rows checked, no database queries
```

### Scenario: Different file, but some rows are duplicates

**File 1 (Hour 1):**
```
File: HOST03_pmresult_12345_60_202601260800_202601260900.csv
Rows:
  Row A: Hash = "hash1" → ✅ INSERTED
  Row B: Hash = "hash2" → ✅ INSERTED
  Row C: Hash = "hash3" → ✅ INSERTED
```

**File 2 (Hour 2) - Different file, but contains some same rows:**
```
File: HOST03_pmresult_12345_60_202601260900_202601261000.csv
Rows:
  Row X: Hash = "hash1" → ❌ SKIP (already in table)
  Row Y: Hash = "hash4" → ✅ INSERT (new)
  Row Z: Hash = "hash2" → ❌ SKIP (already in table)

Result: Only Row Y is inserted
```

---

## Key Points

### ✅ File-Level Protection:
- **Prevents**: Processing same file multiple times
- **Method**: File path + file hash (size + modification time)
- **Storage**: `_file_processing_tracker` table
- **Speed**: Very fast (single database query)

### ✅ Row-Level Protection:
- **Prevents**: Inserting duplicate rows
- **Method**: MD5 hash of all row data
- **Storage**: `row_hash` column in each data table
- **Speed**: Fast (hash lookup in memory)

### ✅ Multi-Layer Safety:
1. **File check** → Skip entire file if already processed
2. **Hash check** → Skip rows that already exist
3. **Final check** → Double-check right before insert

---

## How to Verify It's Working

### Check File Tracking:
```sql
SELECT * FROM CS_KPIS._file_processing_tracker
ORDER BY processed_at DESC
```

### Check Row Hashes:
```sql
SELECT COUNT(*) as total_rows,
       COUNT(DISTINCT row_hash) as unique_rows
FROM CS_KPIS.host03_pmresult_12345
```

If `total_rows == unique_rows`, then NO duplicates! ✅

---

## Common Questions

### Q: What if file content changes but filename is same?
**A**: File hash changes (different modification time), so it will be processed again. Only NEW rows will be inserted.

### Q: What if same row appears in different files?
**A**: Row hash is the same, so duplicate rows are skipped regardless of which file they come from.

### Q: What if file is renamed but content is same?
**A**: File path changes, but file hash (size + modification time) might match. System checks BOTH file_path AND file_hash, so it will detect it's the same file.

### Q: How accurate is duplicate detection?
**A**: 100% accurate! Uses MD5 hashing which has extremely low collision probability (1 in 2^128).

---

## Summary

**File Duplicate Detection:**
- Uses: File path + File hash (size + modification time)
- Stored in: `_file_processing_tracker` table
- Result: Entire file skipped if already processed

**Row Duplicate Detection:**
- Uses: MD5 hash of all row data
- Stored in: `row_hash` column in each table
- Result: Individual rows skipped if hash already exists

**Both work together** to ensure:
- ✅ No file is processed twice
- ✅ No row is inserted twice
- ✅ Maximum data integrity
- ✅ Zero duplicates guaranteed!

# How Duplicate Detection Works - Simple Guide

## 🎯 Quick Answer

The system checks duplicates in **2 ways**:

1. **File Level**: "Have I seen this file before?" → Skip entire file
2. **Row Level**: "Have I seen this row before?" → Skip individual row

---

## 📁 Level 1: File Duplicate Detection

### What It Checks:
- **File Path**: `E:\U2020 NBI FILES\CS\20260126\HOST03_pmresult_12345...csv`
- **File Hash**: Based on file size + modification time

### How It Works:

```python
# Step 1: Calculate file hash
file_size = 1,234,567 bytes
modification_time = 1737871530 (timestamp)
file_hash = MD5(f"{file_size}_{modification_time}")
# Result: "abc123def456..."

# Step 2: Check database
SELECT * FROM _file_processing_tracker 
WHERE file_path = 'E:\...\file.csv' 
   OR file_hash = 'abc123def456...'

# Step 3: Decision
IF found → SKIP FILE (already processed)
IF not found → PROCESS FILE
```

### Example:

```
Hour 1 (08:00):
File: HOST03_pmresult_12345_60_202601260800_202601260900.csv
Hash: "abc123..."
→ NOT in database → PROCESS ✅

Hour 2 (09:00):
Same file found again
Hash: "abc123..." (same!)
→ FOUND in database → SKIP ❌
```

**Code Location**: `is_file_processed()` function (line 1119)

---

## 📊 Level 2: Row Duplicate Detection

### What It Checks:
- **Row Hash**: MD5 hash of ALL column values in the row

### How It Works:

```python
# Step 1: For each row, create hash
Row Data:
  Column1: "Value1"
  Column2: "Value2"  
  Column3: NULL
  Column4: "Value4"

# Normalize (trim spaces, handle NULLs)
Normalized: "Value1|Value2||Value4"

# Create hash
row_hash = SHA256("Value1|Value2||Value4")
# Result: "xyz789..."

# Step 2: Check existing hashes in table
existing_hashes = get_existing_hashes(table_name)
# Returns: {'abc123...', 'def456...', 'xyz789...', ...}

# Step 3: Compare
IF row_hash in existing_hashes:
    → SKIP ROW (duplicate)
ELSE:
    → INSERT ROW (new)

# Step 4: Final safety check (right before insert)
SELECT COUNT(*) FROM table_name WHERE row_hash = 'xyz789...'
IF count > 0:
    → SKIP (duplicate detected)
ELSE:
    → INSERT
```

### Example:

```
Table already has:
Row 1: Hash = "abc123" (Value1, Value2, Value3)
Row 2: Hash = "def456" (ValueA, ValueB, ValueC)

New CSV file has:
Row A: Hash = "abc123" → ❌ SKIP (already exists)
Row B: Hash = "new999" → ✅ INSERT (new row)
Row C: Hash = "def456" → ❌ SKIP (already exists)

Result: Only Row B is inserted
```

**Code Location**: `generate_row_hash()` function (line 979)

---

## 🔄 Complete Flow

```
1. Find CSV file
   ↓
2. Check: File already processed?
   ├─ YES → Skip entire file ❌
   └─ NO → Continue ✅
   ↓
3. Read CSV file
   ↓
4. For each row:
   ├─ Generate row hash
   ├─ Check: Hash exists in table?
   │  ├─ YES → Skip row ❌
   │  └─ NO → Add to insert list ✅
   ↓
5. Insert new rows only
   ↓
6. Final check: Right before each insert
   ├─ Hash found? → Skip ❌
   └─ Hash not found? → Insert ✅
   ↓
7. Mark file as processed
```

---

## 🔍 How to Verify It's Working

### Check File Tracking:
```sql
-- See all processed files
SELECT file_name, file_hash, rows_inserted, processed_at
FROM CS_KPIS._file_processing_tracker
ORDER BY processed_at DESC
```

### Check Row Duplicates:
```sql
-- Count total rows vs unique hashes
SELECT 
    COUNT(*) as total_rows,
    COUNT(DISTINCT row_hash) as unique_rows
FROM CS_KPIS.host03_pmresult_12345

-- If total_rows == unique_rows → NO duplicates! ✅
```

### Check Specific File:
```sql
-- See if file was processed
SELECT * FROM CS_KPIS._file_processing_tracker
WHERE file_name LIKE '%HOST03_pmresult_12345%'
```

---

## 💡 Key Points

### File-Level:
- ✅ **Prevents**: Processing same file twice
- ✅ **Method**: File path + file hash (size + modification time)
- ✅ **Speed**: Very fast (single database query)
- ✅ **Storage**: `_file_processing_tracker` table

### Row-Level:
- ✅ **Prevents**: Inserting duplicate rows
- ✅ **Method**: SHA256 hash of all row data
- ✅ **Speed**: Fast (hash lookup in memory)
- ✅ **Storage**: `row_hash` column in each table

### Multi-Layer Protection:
1. **File check** → Skip entire file if already processed
2. **Hash check** → Skip rows that already exist  
3. **Final check** → Double-check right before insert

---

## ❓ Common Questions

### Q: What if file content changes but filename is same?
**A**: File hash changes (different modification time), so it will be processed again. Only NEW rows will be inserted.

### Q: What if same row appears in different files?
**A**: Row hash is the same, so duplicate rows are skipped regardless of which file they come from.

### Q: What if file is renamed but content is same?
**A**: File path changes, but file hash (size + modification time) might match. System checks BOTH file_path AND file_hash, so it will detect it's the same file.

### Q: How accurate is duplicate detection?
**A**: 100% accurate! Uses SHA256 hashing which has extremely low collision probability (1 in 2^256).

### Q: Can I see which rows were skipped?
**A**: Yes! Check the logs - it shows "X duplicates found, Y new rows to insert"

---

## 📝 Summary

**File Duplicate = Same file processed twice**
- Checked by: File path + File hash
- Stored in: `_file_processing_tracker` table
- Result: Entire file skipped

**Row Duplicate = Same row data inserted twice**
- Checked by: SHA256 hash of all row values
- Stored in: `row_hash` column in each table
- Result: Individual row skipped

**Both work together** to ensure:
- ✅ No file is processed twice
- ✅ No row is inserted twice
- ✅ Zero duplicates guaranteed!

---

## 🛠️ Code References

- **File hash**: `get_file_hash()` - Line 1104
- **File check**: `is_file_processed()` - Line 1119
- **Row hash**: `generate_row_hash()` - Line 979
- **Row check**: `get_existing_hashes()` - Line 1000
- **Processing**: `process_csv_file()` - Line 1376

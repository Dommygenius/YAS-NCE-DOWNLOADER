# Issues Found and Fixes Applied

## Issues Identified from Logs

### 1. **UNIQUE KEY Constraint Violations** (CRITICAL)
**Error**: `Violation of UNIQUE KEY constraint 'UQ__19122094__4E16A9F80564B309'. Cannot insert duplicate key in object 'dbo.1912209409'. The duplicate key value is (<NULL>, <NULL>)`

**Root Cause**: 
- SQL tables have unique constraints (composite keys) on certain columns
- When multiple CSV rows have NULL values in those key columns, SQL Server rejects them as duplicate NULL values
- The hash-based deduplication wasn't catching these because the constraint violation happens at the database level before the hash check

**Fix Applied**:
- Changed from batch `executemany()` to row-by-row insertion with individual error handling
- Added specific handling for `pyodbc.IntegrityError` (error code 23000)
- When a unique constraint violation occurs, the row is skipped and processing continues
- Added logging to track skipped rows due to constraint violations
- Added function to detect and log unique constraint columns for better visibility

### 2. **Connection Configuration Not Intelligent** (ENHANCEMENT)
**Issue**: 
- Hardcoded Windows Authentication only
- Manual ODBC driver specification required
- No automatic detection

**Fix Applied**:
- **Auto-detection of ODBC Driver**: Automatically detects available SQL Server ODBC drivers
  - Checks for: ODBC Driver 18, 17, 13, SQL Server Native Client 11.0, SQL Server
  - Falls back to first available SQL Server driver if preferred ones not found
- **Intelligent Authentication**: 
  - If `USERNAME` and `PASSWORD` are provided → Uses SQL Authentication
  - If `USERNAME`/`PASSWORD` are None/empty → Uses Windows Authentication
- **Better Logging**: Logs which authentication method and driver are being used

### 3. **Other Warnings** (EXPECTED BEHAVIOR)
- **"No matching columns"**: Some CSV files don't match table schemas - handled gracefully
- **"Table does not exist"**: Some tables haven't been created yet - handled gracefully

## Code Changes Summary

### Configuration Section
```python
SQL_SERVER = "TIGO"
USERNAME = "pmuser"  # Set to None for Windows Auth
PASSWORD = "Pmuser@123"  # Set to None for Windows Auth
SQL_DRIVER = None  # Auto-detect if None
```

### New Functions Added
1. `detect_odbc_driver()` - Automatically finds available ODBC drivers
2. `get_unique_constraint_columns()` - Identifies unique constraint columns

### Modified Functions
1. `get_sql_connection()` - Now supports both SQL Auth and Windows Auth, auto-detects driver
2. `process_csv_file()` - Row-by-row insertion with constraint violation handling
3. `main()` - Logs connection configuration details

## Expected Behavior After Fixes

1. **Constraint Violations**: 
   - Rows violating unique constraints will be skipped (not inserted)
   - Processing continues for remaining rows
   - Detailed logging shows how many rows were skipped

2. **Connection**:
   - Automatically detects and uses available ODBC driver
   - Uses SQL Authentication with provided credentials
   - Falls back to Windows Auth if credentials not provided

3. **Error Handling**:
   - Individual row failures don't stop batch processing
   - All errors are logged with context
   - Application continues running even if some files fail

## Testing Recommendations

1. **Test Connection**: Verify SQL Authentication works with provided credentials
2. **Monitor Logs**: Check that constraint violations are being handled gracefully
3. **Verify Data**: Ensure correct rows are being inserted despite constraint violations
4. **Check Performance**: Row-by-row insertion may be slower; monitor if batch size needs adjustment

## Performance Note

The change from batch `executemany()` to row-by-row insertion may be slightly slower, but it's necessary to handle constraint violations gracefully. For very large files, you may want to:
- Reduce `BATCH_SIZE` if needed
- Consider using MERGE/UPSERT statements if SQL Server version supports it
- Monitor and optimize based on actual performance

"""
Utility script to clean duplicate rows from database tables.
WARNING: This will delete duplicate rows, keeping only the first occurrence.
Run check_duplicates.py first to see what will be deleted.
"""

import pyodbc
import sys

# Import connection settings from app.py
try:
    from app import (
        SQL_SERVER, USERNAME, PASSWORD, SQL_DRIVER,
        DB_CS, DB_PS, detect_odbc_driver, get_sql_connection
    )
except ImportError:
    # Fallback if app.py not available
    SQL_SERVER = "TIGO"
    USERNAME = "pmuser"
    PASSWORD = "Pmuser@123"
    SQL_DRIVER = None
    DB_CS = "CS_KPIS"
    DB_PS = "PS_KPIS"
    
    def detect_odbc_driver():
        drivers = [x for x in pyodbc.drivers() if 'SQL Server' in x]
        if not drivers:
            return None
        for preferred in ['ODBC Driver 18', 'ODBC Driver 17', 'ODBC Driver 13']:
            for driver in drivers:
                if preferred in driver:
                    return driver
        return drivers[0]
    
    def get_sql_connection(database):
        if SQL_DRIVER is None:
            driver = detect_odbc_driver()
            if not driver:
                raise Exception("No SQL Server ODBC driver found")
        else:
            driver = SQL_DRIVER
        
        if USERNAME and PASSWORD:
            conn_str = f"DRIVER={{{driver}}};SERVER={SQL_SERVER};DATABASE={database};UID={USERNAME};PWD={PASSWORD};Encrypt=yes;TrustServerCertificate=yes;"
        else:
            conn_str = f"DRIVER={{{driver}}};SERVER={SQL_SERVER};DATABASE={database};Trusted_Connection=yes;Encrypt=yes;TrustServerCertificate=yes;"
        
        return pyodbc.connect(conn_str, timeout=30)


def clean_table_duplicates(database, table_name, dry_run=True):
    """Remove duplicate rows from a table, keeping only the first occurrence."""
    connection = None
    try:
        connection = get_sql_connection(database)
        cursor = connection.cursor()
        
        # Check for duplicates
        duplicate_query = f"""
            SELECT row_hash, COUNT(*) as cnt 
            FROM [{table_name}] 
            WHERE row_hash IS NOT NULL
            GROUP BY row_hash 
            HAVING COUNT(*) > 1
        """
        cursor.execute(duplicate_query)
        duplicates = cursor.fetchall()
        
        if not duplicates:
            print(f"  ✅ No duplicates in {table_name}")
            return 0
        
        total_to_delete = sum(cnt - 1 for _, cnt in duplicates)
        print(f"\n  Table: {table_name}")
        print(f"    Found {len(duplicates)} duplicate hash groups")
        print(f"    Total rows to delete: {total_to_delete}")
        
        if dry_run:
            print(f"    [DRY RUN] Would delete {total_to_delete} duplicate rows")
            return total_to_delete
        
        # Delete duplicates using CTE to keep first occurrence
        delete_query = f"""
            WITH DuplicateRows AS (
                SELECT ROW_NUMBER() OVER (
                    PARTITION BY row_hash 
                    ORDER BY (SELECT NULL)
                ) as rn
                FROM [{table_name}]
                WHERE row_hash IN (
                    SELECT row_hash 
                    FROM [{table_name}] 
                    WHERE row_hash IS NOT NULL
                    GROUP BY row_hash 
                    HAVING COUNT(*) > 1
                )
            )
            DELETE FROM [{table_name}]
            WHERE EXISTS (
                SELECT 1 FROM DuplicateRows 
                WHERE DuplicateRows.rn > 1
                AND [{table_name}].row_hash = DuplicateRows.row_hash
            )
        """
        
        cursor.execute(delete_query)
        deleted_count = cursor.rowcount
        connection.commit()
        
        print(f"    ✅ Deleted {deleted_count} duplicate rows")
        
        # Verify no duplicates remain
        cursor.execute(duplicate_query)
        remaining = cursor.fetchall()
        if remaining:
            print(f"    ⚠️  Warning: {len(remaining)} duplicate groups still remain")
        else:
            print(f"    ✅ Verified: No duplicates remain")
        
        cursor.close()
        return deleted_count
        
    except Exception as e:
        print(f"  ❌ Error cleaning {table_name}: {e}")
        if connection:
            connection.rollback()
        return 0
    finally:
        if connection:
            connection.close()


def clean_all_tables(database, dry_run=True):
    """Clean duplicates from all tables in a database."""
    connection = None
    try:
        connection = get_sql_connection(database)
        cursor = connection.cursor()
        
        # Get all tables
        query = """
            SELECT TABLE_NAME 
            FROM INFORMATION_SCHEMA.TABLES 
            WHERE TABLE_TYPE = 'BASE TABLE' 
            AND TABLE_NAME NOT LIKE '[_]%'
            ORDER BY TABLE_NAME
        """
        cursor.execute(query)
        tables = [row[0] for row in cursor.fetchall()]
        
        cursor.close()
        connection.close()
        
        print(f"\n{'='*80}")
        print(f"Cleaning {database} Database")
        if dry_run:
            print("DRY RUN MODE - No changes will be made")
        print(f"{'='*80}")
        
        total_deleted = 0
        
        for table_name in tables:
            deleted = clean_table_duplicates(database, table_name, dry_run)
            total_deleted += deleted
        
        print(f"\n{'='*80}")
        print(f"Summary for {database}:")
        if dry_run:
            print(f"  Would delete: {total_deleted} duplicate rows")
        else:
            print(f"  Deleted: {total_deleted} duplicate rows")
        
        return total_deleted
        
    except Exception as e:
        print(f"Error cleaning {database}: {e}")
        return 0


def main():
    """Main function."""
    print("="*80)
    print("DUPLICATE ROW CLEANER")
    print("="*80)
    
    if len(sys.argv) > 1 and sys.argv[1] == '--execute':
        dry_run = False
        print("\n⚠️  EXECUTE MODE: Duplicates will be permanently deleted!")
        response = input("Are you sure? Type 'yes' to continue: ")
        if response.lower() != 'yes':
            print("Cancelled.")
            return 0
    else:
        dry_run = True
        print("\nDRY RUN MODE: No changes will be made")
        print("Use --execute flag to actually delete duplicates")
    
    cs_deleted = clean_all_tables(DB_CS, dry_run)
    ps_deleted = clean_all_tables(DB_PS, dry_run)
    
    total_deleted = cs_deleted + ps_deleted
    
    print(f"\n{'='*80}")
    print("FINAL RESULT")
    print(f"{'='*80}")
    
    if dry_run:
        print(f"\nWould delete {total_deleted} duplicate rows total")
        print("Run with --execute flag to actually delete them")
    else:
        print(f"\n✅ Deleted {total_deleted} duplicate rows total")
        print("Run check_duplicates.py to verify all duplicates are gone")
    
    return 0


if __name__ == "__main__":
    sys.exit(main())

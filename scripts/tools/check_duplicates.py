"""
Utility script to check for duplicate rows in database tables.
Run this to verify duplicate detection is working correctly.
"""

import pyodbc
import sys
from collections import Counter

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
        # Prefer newer drivers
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


def check_table_duplicates(database, table_name):
    """Check for duplicate row_hashes in a table."""
    connection = None
    try:
        connection = get_sql_connection(database)
        cursor = connection.cursor()
        
        # Check if table exists
        check_table = """
            SELECT COUNT(*) 
            FROM INFORMATION_SCHEMA.TABLES 
            WHERE TABLE_NAME = ?
        """
        cursor.execute(check_table, table_name)
        if cursor.fetchone()[0] == 0:
            print(f"  Table {table_name} does not exist")
            return None
        
        # Check if row_hash column exists
        check_column = """
            SELECT COUNT(*) 
            FROM INFORMATION_SCHEMA.COLUMNS 
            WHERE TABLE_NAME = ? AND COLUMN_NAME = 'row_hash'
        """
        cursor.execute(check_column, table_name)
        if cursor.fetchone()[0] == 0:
            print(f"  Table {table_name} has no row_hash column")
            return None
        
        # Get total rows
        cursor.execute(f"SELECT COUNT(*) FROM [{table_name}]")
        total_rows = cursor.fetchone()[0]
        
        # Get unique hashes
        cursor.execute(f"SELECT COUNT(DISTINCT row_hash) FROM [{table_name}] WHERE row_hash IS NOT NULL")
        unique_hashes = cursor.fetchone()[0]
        
        # Find duplicate hashes
        duplicate_query = f"""
            SELECT row_hash, COUNT(*) as cnt 
            FROM [{table_name}] 
            WHERE row_hash IS NOT NULL
            GROUP BY row_hash 
            HAVING COUNT(*) > 1
            ORDER BY cnt DESC
        """
        cursor.execute(duplicate_query)
        duplicates = cursor.fetchall()
        
        return {
            'total_rows': total_rows,
            'unique_hashes': unique_hashes,
            'duplicate_count': len(duplicates),
            'duplicates': duplicates
        }
        
    except Exception as e:
        print(f"  Error checking {table_name}: {e}")
        return None
    finally:
        if connection:
            connection.close()


def check_all_tables(database):
    """Check all tables in a database for duplicates."""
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
        print(f"Checking {database} Database")
        print(f"{'='*80}")
        
        total_duplicates = 0
        tables_with_duplicates = []
        
        for table_name in tables:
            result = check_table_duplicates(database, table_name)
            if result:
                print(f"\n  Table: {table_name}")
                print(f"    Total Rows: {result['total_rows']:,}")
                print(f"    Unique Hashes: {result['unique_hashes']:,}")
                
                if result['duplicate_count'] > 0:
                    print(f"    ⚠️  DUPLICATES FOUND: {result['duplicate_count']} duplicate hashes")
                    total_duplicates += result['duplicate_count']
                    tables_with_duplicates.append(table_name)
                    
                    # Show top 10 duplicates
                    print(f"    Top duplicate hashes:")
                    for dup_hash, cnt in result['duplicates'][:10]:
                        print(f"      Hash {dup_hash[:20]}... appears {cnt} times")
                else:
                    print(f"    ✅ No duplicates found")
        
        print(f"\n{'='*80}")
        print(f"Summary for {database}:")
        print(f"  Tables checked: {len(tables)}")
        print(f"  Tables with duplicates: {len(tables_with_duplicates)}")
        print(f"  Total duplicate groups: {total_duplicates}")
        
        if tables_with_duplicates:
            print(f"\n  ⚠️  Tables with duplicates:")
            for tbl in tables_with_duplicates:
                print(f"    - {tbl}")
        else:
            print(f"\n  ✅ All tables are clean - no duplicates found!")
        
        return len(tables_with_duplicates) == 0
        
    except Exception as e:
        print(f"Error checking {database}: {e}")
        return False


def main():
    """Main function to check all databases."""
    print("="*80)
    print("DUPLICATE ROW CHECKER")
    print("="*80)
    print("\nThis script checks for duplicate row_hashes in all tables.")
    print("If duplicates are found, it means duplicate detection is not working correctly.\n")
    
    cs_clean = check_all_tables(DB_CS)
    ps_clean = check_all_tables(DB_PS)
    
    print(f"\n{'='*80}")
    print("FINAL RESULT")
    print(f"{'='*80}")
    
    if cs_clean and ps_clean:
        print("\n✅ SUCCESS: All tables are clean - no duplicates found!")
        print("   Duplicate detection is working correctly.")
        return 0
    else:
        print("\n⚠️  WARNING: Duplicates found in one or more tables!")
        print("   This indicates duplicate detection needs to be fixed.")
        print("\n   Recommendations:")
        print("   1. Check logs for hash generation issues")
        print("   2. Verify row_hash column has UNIQUE constraint")
        print("   3. Clean duplicate rows manually if needed")
        print("   4. Re-run import with fixed duplicate detection")
        return 1


if __name__ == "__main__":
    sys.exit(main())

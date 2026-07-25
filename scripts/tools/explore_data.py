"""Quick exploration of Original vs Automated Import Excel files."""
import pandas as pd
import sys
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent
ORIGINAL = DATA_DIR / "Original.xlsx"
AUTOMATED = DATA_DIR / "Automated Import.xlsx"

def explore(path, name):
    xl = pd.ExcelFile(path)
    print(f"\n{'='*60}\n{name}: {path.name}\n{'='*60}")
    print("Sheets:", xl.sheet_names)
    for sheet in xl.sheet_names:
        df = pd.read_excel(path, sheet_name=sheet, nrows=5)
        print(f"\n--- Sheet: {sheet} ---")
        print("Shape:", df.shape)
        print("Columns:", list(df.columns))
        print("Dtypes:\n", df.dtypes)
        print("Sample (first 2 rows):")
        print(df.head(2).to_string())

if __name__ == "__main__":
    explore(ORIGINAL, "ORIGINAL")
    explore(AUTOMATED, "AUTOMATED IMPORT")

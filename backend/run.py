"""
Backend entrypoint for the KPI pipeline.

Keeps compatibility with existing root-level app.py while providing
a clearer backend path for service runners and operators.
"""

import os
import sys

# Ensure the project root (parent of this backend/ folder) is importable when
# this file is executed directly (python backend/run.py), since Python only
# adds the script's own directory to sys.path by default.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from app import main


if __name__ == "__main__":
    main()

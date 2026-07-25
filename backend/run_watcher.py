"""
Continuous watcher launcher for the NCE Downloader project.
"""

import os
import sys

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from continuous_watch import main


if __name__ == "__main__":
    raise SystemExit(main())

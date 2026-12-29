# /// script
# requires-python = ">=3.11"
# dependencies = ["pymongo>=4.10"]
# ///
"""Database and project admin, run by /workbench:setup: up, down, status, backup, restore, init, approve-checks, ..."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from workbench.db import main  # noqa: E402

main()

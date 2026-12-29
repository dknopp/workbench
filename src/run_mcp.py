# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2.3,<3", "pymongo>=4.10", "fastembed>=0.5,<1"]
# ///
"""Entry point for the MCP server; .mcp.json runs it with `uv run --script`, so its dependencies live in a uv cache."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from workbench.server import main  # noqa: E402

main()

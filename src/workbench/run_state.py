"""One small file per repository that says how its unattended run stands, for the hook that runs after tool calls: it must
not wait for the database. Standard library only."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from workbench.config import home, norm
from workbench.worktrees import FOLDER


def _path(root: Path) -> Path:
    return home() / "runs" / (hashlib.sha256(norm(root).encode()).hexdigest()[:16] + ".json")


def write(root: Path, run: str, ends: float, verdict: str) -> None:
    """Save the state of the run in this main checkout, replacing the file in one step."""
    target = _path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(f".{os.getpid()}.part")
    partial.write_text(json.dumps({"run": run, "ends": ends, "verdict": verdict}), encoding="utf-8")
    partial.replace(target)


def read(root: Path) -> dict:
    """What was saved, or {}."""
    try:
        return json.loads(_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def main_checkout(cwd: Path) -> Path | None:
    """The main checkout that an agent's worktree belongs to, from its path alone."""
    return next((p.parents[1] for p in (cwd, *cwd.parents) if p.parts[-2:] == FOLDER.parts), None)

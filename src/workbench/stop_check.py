"""A small file per session, which tells the stop check whether work happened since the session last recorded any.

The SessionStart hook saves what the checkout looks like, the tools save it again whenever progress is recorded, and the
Stop hook compares. Standard library only, because the hooks import it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from workbench.config import home


def fingerprint(root: str | Path) -> str:
    """HEAD plus `git status`: changes when work happens in the checkout."""

    def git(*a: str) -> bytes:
        return subprocess.run(
            ["git", *a], cwd=root, capture_output=True, timeout=5, stdin=subprocess.DEVNULL, check=False
        ).stdout

    return hashlib.sha256(git("rev-parse", "HEAD") + git("status", "--porcelain")).hexdigest()


def session_path(session: str) -> Path:
    """The file that the stop check keeps for a session."""
    return home() / "sessions" / (re.sub(r"[^\w-]", "_", session) + ".json")


def read_session(session: str) -> dict:
    """A session's file, or {} when there is none or it can't be read."""
    try:
        return json.loads(session_path(session).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_session(session: str, **fields: Any) -> None:
    """Merge fields into a session's file, replacing it in one step."""
    target = session_path(session)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(f".{os.getpid()}.tmp")
    partial.write_text(json.dumps({**read_session(session), **fields}), encoding="utf-8")
    partial.replace(target)


def mark_recorded(session: str, root: str | Path) -> None:
    """The session has just saved its progress, so the stop check starts again from the checkout as it is now."""
    write_session(session, root=str(root), fingerprint=fingerprint(root), at=time.time())

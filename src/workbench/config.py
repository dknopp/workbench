"""Settings and paths. Standard library only, because every hook imports it."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from workbench.exceptions import WorkbenchError

CONFIG = ".workbench.toml"
HOUR, DAY = 3600, 86400  # seconds
MINUTES_UP_TO, HOURS_UP_TO = 1.5 * HOUR, 2 * DAY  # when `ago` changes to the next unit
FEATURES = "wb/feature/"  # branches that only Workbench itself pushes to: see tasks/features.py
TOOL_PREFIX = "mcp__plugin_workbench_workbench__"


def home() -> Path:
    """The folder for the connection file, backups, logs and models."""
    return Path(os.environ.get("WORKBENCH_HOME") or Path.home() / ".claude" / "workbench")


def native(path: str) -> str:
    """Git Bash `/c/...` -> `C:/...` on Windows; other paths unchanged."""
    path = (path or "").strip().strip("\"'")
    drive = re.match(r"^/([a-zA-Z])(/.*)?$", path)
    return f"{drive.group(1).upper()}:{drive.group(2) or '/'}" if drive and os.name == "nt" else path


def norm(path: str | Path) -> str:
    """A path for comparison: native, resolved, case-folded on Windows."""
    resolved = str(Path(native(str(path))).resolve())
    return resolved.casefold() if os.name == "nt" else resolved


def ago(moment: float) -> str:
    """How long ago a time was, in words."""
    seconds = max(0, time.time() - moment)
    if seconds < MINUTES_UP_TO:
        return f"{seconds / 60:.0f} min ago"
    return f"{seconds / HOUR:.0f} h ago" if seconds < HOURS_UP_TO else f"{seconds / DAY:.0f} days ago"


def find(cwd: str | Path) -> Path | None:
    """The nearest folder at or above `cwd` that is set up for Workbench."""
    start = Path(native(str(cwd or "."))).resolve()
    return next((d for d in (start, *start.parents) if (d / CONFIG).is_file()), None)


@dataclass
class Config:
    """One repository's settings, with the defaults filled in."""

    root: Path
    project: str
    base: str = "main"
    checks: list[str] = field(default_factory=list)
    check_timeout: float = 20
    gates: dict = field(default_factory=dict)
    leases: dict = field(default_factory=dict)
    review_rounds: int = 2
    ticket_posts: bool = False  # post status and pull request links to tickets without asking
    memory: dict = field(default_factory=dict)
    stop_check: dict = field(default_factory=dict)

    @property
    def checks_hash(self) -> str:
        """Identifies the check commands; the user approves this hash."""
        return hashlib.sha256(json.dumps(self.checks).encode()).hexdigest()


def load(root: Path) -> Config:
    """Read a repository's settings file."""
    path = root / CONFIG
    if not path.is_file():
        raise WorkbenchError(
            f"{root.as_posix()} isn't set up for Workbench (no {CONFIG}). The user can run /workbench:setup."
        )
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise WorkbenchError(f"{path.as_posix()} isn't valid TOML: {error}") from None
    project, checks = raw.get("project", {}), raw.get("checks", {})
    if not project.get("repo"):
        raise WorkbenchError(f"{path.as_posix()} needs `repo` under [project]")
    return Config(
        root=root,
        project=project["repo"],
        base=project.get("base_branch", "main"),
        checks=[str(c) for c in checks.get("commands", [])],
        check_timeout=float(checks.get("timeout_minutes", 20)),
        gates={
            "approval": False,
            "review": False,  # only for risky tasks: a review costs about as much as another worker
            "ship": True,
            **{k: v for k, v in raw.get("gates", {}).items() if isinstance(v, bool)},
        },
        leases={"work": 180, "review": 60, **raw.get("leases", {})},
        review_rounds=int(raw.get("review", {}).get("max_rounds", 2)),
        ticket_posts=raw.get("tickets", {}).get("auto_post") is True,
        memory={
            "share": False,
            "cap": 2000,
            "recall": 5,
            "recall_harness": 2,
            "dedupe": 0.88,
            "dedupe_harness": 0.85,
            **raw.get("memory", {}),
        },
        stop_check={"enabled": True, "every_minutes": 45, **raw.get("stop_check", {})},
    )

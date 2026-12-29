# /// script
# requires-python = ">=3.11"
# dependencies = ["pymongo>=4.10"]
# ///
"""SessionStart: tells the session where the work stands. Runs on every source; after a compaction it matters most.

Reads the database with a 2-second limit and never starts it (the server does). Any error means no context, never a
broken session. It doesn't load the embedding model: it shows the most used lessons, and task_open finds the relevant ones.
"""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from workbench import config, gitops, stop_check  # noqa: E402

LIMIT = 4000


def report(cwd: Path, session: str) -> str:
    """What the session should know: its tasks, what is ready, what waits for the user, checks and lessons."""
    # Only now, so that a session elsewhere doesn't wait for the database driver to load
    from workbench import briefing  # noqa: PLC0415
    from workbench.store import open_store  # noqa: PLC0415

    settings = config.load(gitops.main_root(cwd))
    top, branch, head = gitops.toplevel(cwd), gitops.branch(cwd), gitops.head(cwd)
    where = f"branch {branch}" if branch else f"detached HEAD {head[:7]}"
    lines = [f"Workbench: {settings.project} on {where} (session {session})"]
    try:
        store = open_store(timeout_ms=2000, autostart=False)
        lines += briefing.session_lines(store, settings, session, top, head)
        lines.append(
            "Before starting on a task, claim it with task_claim. Record progress with task_update; find past work with search."
        )
    except Exception as error:  # noqa: BLE001
        lines.append(
            f"(Workbench's database isn't answering: {type(error).__name__}. Using a Workbench tool starts it.)"
        )
    text = "\n".join(lines)
    return text if len(text) <= LIMIT else text[: LIMIT - 1] + "…"


def main() -> None:
    """Print the report for the session described on stdin, and remember the checkout's state for the stop check."""
    payload = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
    cwd, session = Path(config.native(payload.get("cwd") or ".")), payload.get("session_id") or ""
    root = config.find(cwd)
    if root is None:
        below = [p.parent.as_posix() for p in sorted(cwd.glob(f"*/{config.CONFIG}"))[:8]]
        if below:
            print(  # noqa: T201 - stdout is the hook's answer
                "Workbench is set up in: " + ", ".join(below) + ". Pass a repository's path as `worktree` to its tools."
            )
        return
    print(report(cwd, session))  # noqa: T201 - stdout is the hook's answer
    if session and not stop_check.read_session(session).get("fingerprint"):  # kept on compact and resume
        top = gitops.toplevel(cwd)
        stop_check.write_session(session, root=str(top), fingerprint=stop_check.fingerprint(top))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    with contextlib.suppress(Exception):
        main()

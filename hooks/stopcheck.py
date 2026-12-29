# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Stop: when a session changed files since it last recorded progress, ask once for a note or a lesson.

Uses local files only. Never blocks twice in a row, asks at most every `[stop_check] every_minutes`, and never twice for
the same state of the checkout.
"""

from __future__ import annotations

import contextlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from workbench import config, stop_check  # noqa: E402

ASK = (
    "workbench: files changed since this session last recorded anything. If you hold a task, call task_update with "
    "action=progress (what is done, what is next). Otherwise, if you learned something reusable, call remember. "
    "If neither fits, just stop."
)


def decide(payload: dict, now: float) -> dict | None:
    """Block the stop once, with a request to record progress, or None to let the session stop."""
    session = payload.get("session_id") or ""
    if payload.get("stop_hook_active") or not session:
        return None
    seen = stop_check.read_session(session)
    root = config.find(seen.get("root") or payload.get("cwd") or ".")
    if root is None or not seen.get("fingerprint"):
        return None
    settings = config.load(root).stop_check
    if (
        not settings["enabled"]
        or now - max(seen.get("at", 0), seen.get("asked_at", 0)) < settings["every_minutes"] * 60
    ):
        return None
    current = stop_check.fingerprint(seen["root"])
    if current in (seen["fingerprint"], seen.get("asked")):
        return None
    stop_check.write_session(session, asked=current, asked_at=now)
    return {"decision": "block", "reason": ASK}


def main() -> None:
    """Answer the Stop event described on stdin."""
    if verdict := decide(json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace")), time.time()):
        print(json.dumps(verdict))  # noqa: T201 - stdout is the hook's answer


if __name__ == "__main__":
    with contextlib.suppress(Exception):
        main()

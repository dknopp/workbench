# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""PostToolUse: tells the agents of an unattended run that its time is up. Reads one small file, never the database, and
repeats itself at most every 10 minutes. Silent for everyone else."""

from __future__ import annotations

import contextlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from workbench import config, run_state, stop_check  # noqa: E402

REMIND_SECONDS = 600
TIME_IS_UP = {
    "workbench:worker": "If you are only minutes from submitting, submit. Otherwise commit what you have and call "
    "task_update with action=release, checkpoint=true and a text that says what is done and what is next. Then stop.",
    "workbench:reviewer": "Finish with what you have seen so far: call task_review, then stop.",
}


def decide(payload: dict, now: float) -> str | None:
    """What to tell this agent, or None."""
    told = TIME_IS_UP.get(payload.get("agent_type") or "")
    root = told and run_state.main_checkout(Path(config.native(payload.get("cwd") or "")))
    state = run_state.read(root) if root else {}
    if not state or (state["verdict"] == "ok" and now < state["ends"]):
        return None
    agent = f"agent-{payload.get('agent_id')}"
    before = stop_check.read_session(agent)
    if before.get("told") == state["verdict"] and now - before["told_at"] < REMIND_SECONDS:
        return None
    stop_check.write_session(agent, told=state["verdict"], told_at=now)
    if state["verdict"] == "ended":
        return f"workbench: run {state['run']} has ended, and your job with it. Stop now."
    return f"workbench: the time of run {state['run']} is up. {told}"


def main() -> None:
    """Answer the tool call described on stdin."""
    if text := decide(json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace")), time.time()):
        answer = {"hookEventName": "PostToolUse", "additionalContext": text}
        print(json.dumps({"hookSpecificOutput": answer}))  # noqa: T201 - stdout is the hook's answer


if __name__ == "__main__":
    with contextlib.suppress(Exception):
        main()

# /// script
# requires-python = ">=3.11"
# dependencies = ["pymongo>=4.10"]
# ///
"""SubagentStop, for the agents of unattended runs: one that still holds its task is told how to submit it.

It asks twice at most. After that the agent may stop, and the dispatcher gives the job to another one."""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from workbench import config, gitops, stop_check, worktrees  # noqa: E402

ASK_AT_MOST = 2
HOW = {
    "work": (
        "Done: task_verify, open the pull request, then task_finish({where}, summary, criteria, pr_url, lessons). "
        "Only the user can help: task_update({where}, action=block, text). "
        "Neither: task_update({where}, action=release, checkpoint=true, text=what is done and what is next)."
    ),
    "review": (
        "Call task_review({where}, verdict, summary, findings). "
        "Only if the user must settle something first: task_update({where}, action=block, text)."
    ),
}


def held(cwd: Path) -> dict | None:
    """The task that the agent in this worktree still holds."""
    # Only now, so that other agents don't wait for the database driver to load
    from workbench.store import open_store  # noqa: PLC0415

    settings = config.load(gitops.main_root(cwd))
    holder = config.norm(gitops.toplevel(cwd))
    query = {"project": settings.project, "claim.holder": holder}
    return open_store(timeout_ms=2000, autostart=False).collection("tasks").find_one(query)


def reason(cwd: str) -> str | None:
    """Why the agent shouldn't stop yet, with the exact calls, or None."""
    path = Path(config.native(cwd))
    if not worktrees.opened(path):
        return (
            f"workbench: you haven't opened your task. Call task_open with the task and job code from your prompt and "
            f"worktree={cwd}. If it is refused, say why and stop."
        )
    task = held(path)
    if not task:
        return None
    how = HOW[task["claim"]["kind"]].format(where=f"task=T{task['number']}, worktree={cwd}")
    return f"workbench: you still hold T{task['number']}, so nothing is submitted. {how}"


def decide(payload: dict) -> dict | None:
    """Block the stop with what is missing, or None to let the agent stop."""
    agent = f"agent-{payload.get('agent_id')}"
    asked = stop_check.read_session(agent).get("asked_to_submit", 0)
    if payload.get("agent_type") not in ("workbench:worker", "workbench:reviewer") or asked >= ASK_AT_MOST:
        return None
    if not (why := reason(payload.get("cwd") or "")):
        return None
    stop_check.write_session(agent, asked_to_submit=asked + 1)
    return {"decision": "block", "reason": why}


def main() -> None:
    """Answer the SubagentStop event described on stdin."""
    if verdict := decide(json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace"))):
        print(json.dumps(verdict))  # noqa: T201 - stdout is the hook's answer


if __name__ == "__main__":
    with contextlib.suppress(Exception):
        main()

# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""PreToolUse, for shell commands and Workbench's tools: keeps the user's decisions the user's, even in auto mode.

It matches text, so it is a safety net and not a security boundary; GitHub branch protection is that.

Workbench's tools, anywhere:
* ask   - task_decide approve or drop, taking over another session's task, and ending a run to start another.
* deny  - tools a subagent has no business with, and any `worktree` that isn't the subagent's own. One server serves a
          session and all its agents, so this is what stops an agent acting on another's task.
* allow - the rest, in a repository set up for Workbench. Fills in `session` (and `worktree`) for main sessions.

Shell commands, in a repository set up for Workbench (the cwd, or a directory the command changes to):
* ask   - merging a PR, also through `gh api`; pushing to the default branch. Approving check commands: anywhere.
* deny  - force-pushing to the default branch, and to Workbench's own agents everything it would ask about: nobody is
          there to answer, and those decisions are never theirs. Nor may they push to a feature branch themselves.
"""

from __future__ import annotations

import contextlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from workbench import config, gitops, pushes  # noqa: E402
from workbench.exceptions import WorkbenchError  # noqa: E402

MERGES = [
    (re.compile(r"\bgh\s+pr\s+merge\b"), "Merging a PR is your call."),
    (
        re.compile(r"\bgh\s+api\b.*?(/merges?\b|mergePullRequest|enablePullRequestAutoMerge|mergeBranch)", re.S),
        "Merging through the API is your call.",
    ),
]
APPROVE_CHECKS = re.compile(r"run_admin\.py\b.*\bapprove-checks\b", re.S)
CD = re.compile(r"""\b(?:cd|pushd|Set-Location)[ \t]+("[^"\n]*"|'[^'\n]*'|[^\s;&|()<>'"]+)""", re.I)

ANY_AGENT = {"remember", "search", "sync"}
AGENT_TOOLS = {
    "workbench:worker": ANY_AGENT | {"task_open", "task_update", "task_verify", "task_finish"},
    "workbench:reviewer": ANY_AGENT | {"task_open", "task_update", "task_review"},
}


def answer(decision: str, reason: str, **more: Any) -> dict:
    """A PreToolUse decision in Claude Code's format."""
    return {"permissionDecision": decision, "permissionDecisionReason": f"workbench guard: {reason}", **more}


def for_agent(tool: str, tool_input: dict, payload: dict) -> dict:
    """Subagents get only their own tools, in their own checkout, and never a main session's identity."""
    kind, cwd = payload.get("agent_type") or "", payload.get("cwd") or ""
    if tool not in AGENT_TOOLS.get(kind, ANY_AGENT):
        return answer("deny", f"{tool} is for the main session, not for this agent.")
    if tool == "remember" and tool_input.get("remove"):
        return answer("deny", "removing lessons is for the main session.")
    if kind == "workbench:reviewer" and tool == "task_update" and tool_input.get("action") != "block":
        return answer("deny", "a reviewer may only block a task.")
    if tool.startswith("task_") and (
        not tool_input.get("worktree") or config.norm(tool_input["worktree"]) != config.norm(cwd)
    ):
        return answer(
            "deny",
            f"pass worktree = your current working directory ({cwd}), not {tool_input.get('worktree') or 'nothing'}.",
        )
    # updatedInput replaces the whole input, so every other field is copied
    new = {**tool_input, "session": ""}
    if tool == "task_open":  # the server only prepares the worktree that carries this id
        new["agent"] = payload["agent_id"]
    return answer("allow", "Workbench's own tool.", updatedInput=new)


def for_main(tool: str, tool_input: dict, payload: dict) -> dict | None:
    """Fill in the session and worktree; ask the user about the decisions that are theirs."""
    new = {**tool_input, "session": payload.get("session_id") or ""}
    if not tool_input.get("worktree") and config.find(payload.get("cwd") or "."):
        new["worktree"] = payload["cwd"]
    if tool == "task_open":
        new["agent"] = ""  # only a subagent has one
    if tool == "task_decide" and tool_input.get("decision") in ("approve", "drop"):
        return answer(
            "ask",
            f"{tool_input['decision']} T{str(tool_input.get('task')).upper().removeprefix('T')} is your call.",
            updatedInput=new,
        )
    if tool == "task_claim" and tool_input.get("take_over"):
        return answer("ask", "taking a task from another session is your call.", updatedInput=new)
    if tool == "run" and tool_input.get("replace"):
        return answer("ask", "ending another run is your call.", updatedInput=new)
    if not config.find(new.get("worktree") or payload.get("cwd") or "."):
        return None  # not set up here: normal permissions apply, and the server explains
    return answer("allow", "Workbench's own tool.", updatedInput=new)


def for_shell(command: str, cwd: str) -> dict | None:
    """Ask about or deny merges and pushes in repositories set up for Workbench. None: no opinion."""
    if APPROVE_CHECKS.search(command):
        return answer("ask", "these check commands will run without further prompts. Approving them is your call.")
    merges = next((why for pattern, why in MERGES if pattern.search(command)), None)
    found = pushes.find(command)
    if not merges and not found:
        return None
    here, places = Path(cwd or "."), [Path(cwd or ".")]
    for match in CD.finditer(command):
        here = here / Path(config.native(match.group(1))).expanduser()
        places.append(here)
    verdicts = [for_push(push, here / config.native(push.folder), places) for push in found]
    if merges and any(config.find(place) for place in places):
        verdicts.append(answer("ask", merges))
    return next((v for wanted in ("deny", "ask") for v in verdicts if v and v["permissionDecision"] == wanted), None)


def for_push(push: pushes.Push, folder: Path, places: list[Path]) -> dict | None:
    """The default branch is the user's: ask before a push to it, and never force one."""
    root = next((found for place in (folder, *places) if (found := config.find(place))), None)
    if root is None:
        return None
    protected = {"main", "master"}
    with contextlib.suppress(WorkbenchError):  # settings that can't be read
        protected.add(config.load(root).base)
    if not pushes.reaches(push, protected, lambda: gitops.branch(folder if folder.is_dir() else root)):
        return None
    if push.force:
        return answer("deny", "force-pushing to the default branch is never allowed.")
    return answer("ask", "pushing to the default branch is your call.")


def for_agents_shell(verdict: dict | None, agent: str, command: str) -> dict | None:
    """Workbench's own agents work unattended, so what would ask the user is refused. So is a push to a feature branch:
    task_finish does that, after the checks."""
    if agent in AGENT_TOOLS and any(
        branch.startswith(config.FEATURES) for push in pushes.find(command) for branch in push.branches
    ):
        return answer(
            "deny", "work reaches a feature branch only through task_finish, or a checkpoint of the task that ships it."
        )
    if verdict and verdict["permissionDecision"] == "ask" and agent in AGENT_TOOLS:
        return answer("deny", "that is for the user, never for an agent. Submit your task instead.")
    return verdict


def decide(payload: dict) -> dict | None:
    """The decision for one tool call, or None to leave it to the normal permissions."""
    name, tool_input = payload.get("tool_name") or "", payload.get("tool_input") or {}
    if name.startswith(config.TOOL_PREFIX):
        return (for_agent if payload.get("agent_id") else for_main)(
            name[len(config.TOOL_PREFIX) :], tool_input, payload
        )
    command = str(tool_input.get("command") or "")
    return for_agents_shell(for_shell(command, payload.get("cwd") or ""), payload.get("agent_type") or "", command)


def log(verdict: dict, payload: dict) -> None:
    """Asks and denials are kept in ~/.claude/workbench/guard.log, so the gates can be checked afterwards."""
    with contextlib.suppress(OSError):
        config.home().mkdir(parents=True, exist_ok=True)
        record = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "tool": payload.get("tool_name"),
            "agent": payload.get("agent_type") or "",
            "decision": verdict["permissionDecision"],
            "reason": verdict["permissionDecisionReason"],
        }
        with (config.home() / "guard.log").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record) + "\n")


def main() -> None:
    """Answer the tool call described on stdin."""
    payload = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
    if verdict := decide(payload):
        if verdict.get("permissionDecision") in ("ask", "deny"):
            log(verdict, payload)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **verdict}}))  # noqa: T201 - stdout is the hook's answer


if __name__ == "__main__":
    with contextlib.suppress(Exception):
        main()

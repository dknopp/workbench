"""What the other modules share: finding a task, holding it, and the one way its status changes."""

from __future__ import annotations

import contextlib
import secrets
import time
from pathlib import Path
from typing import Any

from workbench import gitops, memory
from workbench.config import Config
from workbench.exceptions import WorkbenchError
from workbench.store import Store
from workbench.tasks.constants import MAX_NOTE, MAX_PLAN, MOVES


def parse(ref: int | str) -> int:
    """The number in 12, "12" or "T12"."""
    digits = str(ref).strip().upper().removeprefix("T")
    if not digits.isdigit():
        raise WorkbenchError(f"{ref!r} isn't a task number like T12")
    return int(digits)


def get(store: Store, project: str, number: int) -> dict:
    """One task; an unknown number is an error."""
    task = store.collection("tasks").find_one({"_id": f"{project}#T{number}"})
    if task is None:
        raise WorkbenchError(f"there is no T{number} in {project}")
    return task


def expired(task: dict) -> bool:
    """Whether the task's claim has run out."""
    return bool(task.get("claim")) and task["claim"]["expires"] < time.time()


def new_claim(kind: str, holder: str, worktree: str, minutes: float, run: str | None = None) -> dict:
    """A claim that starts now. kind: work or review."""
    now = time.time()
    return {
        "kind": kind,
        "holder": holder,
        "worktree": worktree,
        "run": run,
        "token": secrets.token_hex(8),
        "at": now,
        "expires": now + minutes * 60,
    }


def branch_of(task: dict, cwd: Path) -> str:
    """The branch that holds the task's work. An agent's worktree has a local branch of its own, so a run's jobs always use
    the task's."""
    return task["branch"] if task["claim"]["run"] else gitops.branch(cwd) or task["branch"]


def held(store: Store, settings: Config, number: int, holder: str, kind: str = "") -> dict:
    """The task, if this caller holds it, and for this kind of work if one is given. Also renews the claim."""
    task = get(store, settings.project, number)
    if not task["claim"] or task["claim"]["holder"] != holder:
        raise WorkbenchError(
            f"you don't hold T{number} (it is {task['status']}"
            + (", claimed by someone else" if task["claim"] else "")
            + "). Call task_claim first."
        )
    if kind and task["claim"]["kind"] != kind:
        raise WorkbenchError(f"your claim on T{number} is for {task['claim']['kind']}, not {kind}")
    return touch(store, settings, task)


def touch(store: Store, settings: Config, task: dict, **fields: Any) -> dict:
    """Renew the claim, and save `fields` with it, provided the caller still holds it."""
    now = time.time()
    new = store.collection("tasks").find_one_and_update(
        {"_id": task["_id"], "claim.token": task["claim"]["token"]},
        {"$set": {"claim.expires": now + settings.leases[task["claim"]["kind"]] * 60, "updated": now, **fields}},
        return_document=True,
    )
    if new is None:
        raise WorkbenchError(f"your claim on T{task['number']} was taken by someone else. Stop working on it.")
    return new


def move(  # noqa: PLR0913
    store: Store,
    task: dict,
    target: str,
    *,
    token: str | None = None,
    event: str | None = None,
    only_if: dict | None = None,
    **fields: Any,
) -> dict:
    """The only way a task's status changes. Ends any claim. `only_if` is what else must still be true of the task."""
    from_status, number = task["status"], task["number"]
    if (from_status, target) not in MOVES:
        raise WorkbenchError(f"T{number} is {from_status}, so it can't become {target}")
    query = {"_id": task["_id"], "status": from_status, **({"claim.token": token} if token else {}), **(only_if or {})}
    new = store.collection("tasks").find_one_and_update(
        query,
        {"$set": {"status": target, "claim": None, "updated": time.time(), **fields}, "$inc": {"rev": 1}},
        return_document=True,
    )
    if new is None:
        raise WorkbenchError(
            f"T{number} was changed by someone else in the meantime. Call task_open to see it as it is now."
        )
    store.event(
        task["project"],
        event or target,
        number,
        (task.get("claim") or {}).get("run"),
        from_status=from_status,
        to=target,
    )
    return new


def add_note(store: Store, project: str, number: int, kind: str, text: str, **where: Any) -> None:
    """Save a note with its embedding, cut to the maximum length. Without the model, search adds the embedding later."""
    text = text.strip()[: MAX_PLAN if kind == "plan" else MAX_NOTE]
    vector, model = None, None
    with contextlib.suppress(WorkbenchError):
        vector, model = memory.embed_one(text)
    store.add_note(project, number, kind, text, vector, model, **where)

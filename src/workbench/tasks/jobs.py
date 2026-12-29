"""A job is a claim that a run made for a background agent. The claim exists before the agent does, so its token is the
job's code: the agent gets it in its prompt, and the first task_open with it binds the job to that agent's worktree."""

from __future__ import annotations

from pathlib import Path

from workbench import worktrees
from workbench.config import Config
from workbench.exceptions import WorkbenchError
from workbench.store import Store
from workbench.tasks.common import get, move, touch

ATTEMPTS = 2  # agents that may end without submitting, per task and run, before the task is blocked


def open_job(store: Store, settings: Config, number: int, code: str, cwd: Path, holder: str, agent: str) -> tuple:  # noqa: PLR0913, PLR0917
    """Bind a job to the agent's worktree and prepare that, once. Returns the task and what the checkout holds."""
    task = get(store, settings.project, number)
    claim = task["claim"] or {}
    if claim.get("holder") != holder:
        if not code or not claim.get("run") or claim["token"] != code:
            raise WorkbenchError(
                f"this isn't your job: call task_open for T{number} with the `job` code from your prompt"
            )
        if claim["holder"]:
            raise WorkbenchError(f"another agent already works on T{number} with this job code. Stop.")
    if claim.get("prepared"):
        return touch(store, settings, task), ""
    if why := worktrees.refusal(cwd, agent, settings.base):
        raise WorkbenchError(why)
    task = _bind(store, task, holder, str(cwd))
    prepare = worktrees.for_reviewer if claim["kind"] == "review" else worktrees.for_worker
    said = prepare(cwd, agent, task["branch"], settings.base)
    return touch(store, settings, task, **{"claim.prepared": True}), said


def _bind(store: Store, task: dict, holder: str, worktree: str) -> dict:
    """Of two agents with the same code, one wins."""
    bound = store.collection("tasks").find_one_and_update(
        {"_id": task["_id"], "claim.token": task["claim"]["token"], "claim.holder": {"$in": ["", holder]}},
        {"$set": {"claim.holder": holder, "claim.worktree": worktree}},
        return_document=True,
    )
    if bound is None:
        raise WorkbenchError(f"T{task['number']} was taken by another agent in the meantime. Stop.")
    return bound


def give_up(store: Store, task: dict) -> None:
    """The job's agent ended without submitting. The task can be claimed once more; after that the user must look."""
    claim, failed = task["claim"], task.get("failed") or {}
    count = 1 + (failed.get("count", 0) if failed.get("run") == claim["run"] else 0)
    if count >= ATTEMPTS:
        why = f"{count} agents in a row ended without submitting. The latest notes say how far they got."
        move(store, task, "blocked", token=claim["token"], blocked_reason=why, failed=None)
        return
    failed = {"run": claim["run"], "count": count}
    if claim["kind"] == "work":
        move(store, task, "todo", token=claim["token"], event="abandoned", failed=failed)
        return
    ended = store.collection("tasks").update_one(
        {"_id": task["_id"], "claim.token": claim["token"]}, {"$set": {"claim": None, "failed": failed}}
    )
    if ended.modified_count:
        store.event(task["project"], "abandoned", task["number"], claim["run"], kind="review")

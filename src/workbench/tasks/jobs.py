"""A job is a claim that a run made for a background agent. The claim exists before the agent does, so its token is the
job's code: the agent gets it in its prompt, and the first task_open with it binds the job to that agent's worktree."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from workbench import config, gitops, worktrees
from workbench.config import Config
from workbench.exceptions import WorkbenchError
from workbench.store import Store
from workbench.tasks.common import get, move, touch
from workbench.tasks.features import base_of, only_landing_left, outside

ATTEMPTS = 2  # agents that may end without submitting, per task and run, before the task is blocked


@dataclass(frozen=True)
class Agent:
    """A background agent and the worktree it works in. The guard hook supplies the id; "" is no agent."""

    id: str
    cwd: Path

    @property
    def holder(self) -> str:
        """The name that its claim is held under."""
        return config.norm(self.cwd)


def open_job(store: Store, settings: Config, number: int, code: str, agent: Agent) -> tuple[dict, str]:
    """Bind a job to the agent's worktree and prepare that, once. Returns the task and what the checkout holds."""
    task = get(store, settings.project, number)
    claim = task["claim"] or {}
    if claim.get("holder") != agent.holder:
        if not code or not claim.get("run") or claim["token"] != code:
            raise WorkbenchError(
                f"this isn't your job: call task_open for T{number} with the `job` code from your prompt"
            )
        if claim["holder"]:
            raise WorkbenchError(f"another agent already works on T{number} with this job code. Stop.")
    if claim.get("prepared"):
        return touch(store, settings, task), ""
    if not worktrees.is_agents(agent.cwd, agent.id):
        raise WorkbenchError(worktrees.not_yours(agent.cwd))
    task = _bind(store, task, agent)
    reviewing = claim["kind"] == "review"
    prepare = worktrees.for_reviewer if reviewing else worktrees.for_worker
    # Work that passed review gets nothing but the feature merged in, or it would need another review
    needs_base = outside(store, task) and (reviewing or not only_landing_left(task))
    if task.get("feature"):
        gitops.ensure_branch(agent.cwd, task["feature"], settings.base)
    said = prepare(agent.cwd, agent.id, task["branch"], base_of(settings, task), settings.base if needs_base else "")
    return touch(store, settings, task, **{"claim.prepared": True}), said


def _bind(store: Store, task: dict, agent: Agent) -> dict:
    """Of two agents with the same code, one wins."""
    bound = store.collection("tasks").find_one_and_update(
        {
            "_id": task["_id"],
            "claim.token": task["claim"]["token"],
            "claim.holder": {"$in": ["", agent.holder]},
        },
        {"$set": {"claim.holder": agent.holder, "claim.worktree": str(agent.cwd)}},
        return_document=True,
    )
    if bound is None:
        raise WorkbenchError(f"T{task['number']} was taken by another agent in the meantime. Stop.")
    return bound


def give_up(store: Store, task: dict) -> None:
    """The job's agent didn't submit. The task can be claimed once more; after that the user must look."""
    claim, failed = task["claim"], task.get("failed") or {}
    count = 1 + (failed.get("count", 0) if failed.get("run") == claim["run"] else 0)
    if count >= ATTEMPTS:
        why = f"{count} agents ended without submitting. The latest notes say how far they got."
        move(store, task, "blocked", token=claim["token"], blocked_reason=why, failed=None)
        return
    _free(store, task, "abandoned", {"run": claim["run"], "count": count})


def hand_back(store: Store, task: dict) -> None:
    """The run is over, so the job ends without counting against the task."""
    _free(store, task, "released", None)


def _free(store: Store, task: dict, event: str, failed: dict | None) -> None:
    claim = task["claim"]
    if claim["kind"] == "work":
        move(store, task, "todo", token=claim["token"], event=event, failed=failed)
        return
    ended = store.collection("tasks").update_one(  # a review keeps its status
        {"_id": task["_id"], "claim.token": claim["token"]}, {"$set": {"claim": None, "failed": failed}}
    )
    if ended.modified_count:
        store.event(task["project"], event, task["number"], claim["run"], kind="review")

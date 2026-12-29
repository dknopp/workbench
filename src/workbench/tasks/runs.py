"""Unattended runs: starting one, and keeping its workers busy.

A run has numbered slots, one per worker. Every job's claim holds a slot, and a unique index allows each slot only once. So
however many calls run at the same time, the database refuses one job too many."""

from __future__ import annotations

import contextlib
import time
from dataclasses import dataclass

from pymongo.errors import DuplicateKeyError

from workbench import run_state
from workbench.config import HOUR, Config
from workbench.exceptions import WorkbenchError
from workbench.store import Store
from workbench.tasks.common import expired, new_claim
from workbench.tasks.jobs import give_up, hand_back
from workbench.tasks.read import unfinished

MODEL = "sonnet"  # for tasks that don't name one
AGENTS = {"work": "workbench:worker", "review": "workbench:reviewer"}


@dataclass(frozen=True)
class Job:
    """One agent to start."""

    task: dict

    def dispatch(self) -> dict:
        """What the dispatcher passes to the Agent tool, and the code that identifies the job."""
        name, claim = f"T{self.task['number']}", self.task["claim"]
        verb = "Review" if claim["kind"] == "review" else "Work on"
        return {
            "task": name,
            "job": claim["token"],
            "agent": AGENTS[claim["kind"]],
            "model": self.task["model"] or MODEL,
            "description": f"{verb} {name}",
            "prompt": f"{verb} {name}. Begin with task_open: task={name}, job={claim['token']}, and worktree = your current "
            "working directory. Then follow your instructions.",
        }


def begin(store: Store, settings: Config, session: str, workers: int, hours: float) -> dict:
    """Start a run. A project has one active run at most."""
    if workers < 1 or hours <= 0:
        raise WorkbenchError("a run needs at least 1 worker and a time limit above 0 hours")
    now, name = time.time(), f"R{store.next_run(settings.project)}"
    run = {
        "_id": f"{settings.project}#{name}",
        "project": settings.project,
        "name": name,
        "session": session,
        "workers": workers,
        "started": now,
        "ends": now + hours * HOUR,
        "active": True,
        "wrapping": False,
    }
    try:
        store.collection("runs").insert_one(run)
    except DuplicateKeyError:
        raise WorkbenchError(f"{settings.project} already has an active run") from None
    run_state.write(settings.root, name, run["ends"], "ok")
    return run


def release(store: Store, task: dict) -> None:
    """End a run's job that wasn't submitted. While the run goes on it counts as a failed attempt, so that a task can't be
    picked up and put down for ever."""
    run = store.collection("runs").find_one({"_id": f"{task['project']}#{task['claim']['run']}"})
    if run and verdict(run) == "ok":
        give_up(store, task)
    else:
        hand_back(store, task)


def verdict(run: dict) -> str:
    """ok: start jobs. wrap: start nothing new. ended: the run is over."""
    if not run["active"]:
        return "ended"
    return "wrap" if run["wrapping"] or time.time() >= run["ends"] else "ok"


def fill(store: Store, settings: Config, name: str, ended: list[str]) -> dict:
    """Give up the jobs whose agents ended without submitting, then claim a job for every free slot."""
    run = store.collection("runs").find_one({"_id": f"{settings.project}#{name.strip().upper()}"})
    if run is None:
        raise WorkbenchError(f"there is no run {name} in {settings.project}")
    for task in _running(store, run):
        if task["claim"]["token"] in ended or expired(task):
            with contextlib.suppress(WorkbenchError):  # it changed in the meantime, so there is nothing to give up
                release(store, task)
    now = verdict(run)
    jobs = _claim_free_slots(store, settings, run) if now == "ok" else []
    running = [f"T{task['number']} ({task['claim']['kind']})" for task in _running(store, run)]
    return {
        "verdict": now,
        "dispatch": [job.dispatch() for job in jobs],
        "running": running,
        "waiting": _waiting(store, settings.project),
    }


def _running(store: Store, run: dict) -> list[dict]:
    query = {"project": run["project"], "claim.run": run["name"]}
    return list(store.collection("tasks").find(query).sort("number", 1))


def _claim_free_slots(store: Store, settings: Config, run: dict) -> list[Job]:
    taken = {task["claim"]["slot"] for task in _running(store, run)}
    slots = [f"{run['_id']}/{i}" for i in range(run["workers"])]
    free, jobs = [slot for slot in slots if slot not in taken], []
    for task in Board.read(store, settings.project).candidates():
        while free:
            try:
                claimed = _claim(store, settings, task, run["name"], free[0])
            except DuplicateKeyError:  # another call took this slot
                free.pop(0)
                continue
            if claimed:  # otherwise another call took this task
                free.pop(0)
                jobs.append(Job(claimed))
            break
    return jobs


def _claim(store: Store, settings: Config, task: dict, run: str, slot: str) -> dict | None:
    """Claim a task if it is still as it was read. DuplicateKeyError: the slot is in use."""
    kind = "review" if task["status"] == "review" else "work"
    claim = {**new_claim(kind, "", "", settings.leases[kind], run), "slot": slot, "prepared": False}
    unchanged = {"_id": task["_id"], "status": task["status"], "rev": task["rev"]}
    unchanged["claim.token"] = task["claim"]["token"] if task["claim"] else None
    claimed = store.collection("tasks").find_one_and_update(
        unchanged,
        {
            "$set": {"claim": claim, "status": "review" if kind == "review" else "doing", "updated": time.time()},
            "$inc": {"rev": 1},
        },
        return_document=True,
    )
    if claimed:
        store.event(task["project"], "claimed", task["number"], run, kind=kind)
    return claimed


@dataclass(frozen=True)
class Board:
    """The project's open tasks as they were at one moment."""

    free: list[dict]  # no one holds them
    undone: set[int]  # dependencies of those that aren't done

    @classmethod
    def read(cls, store: Store, project: str) -> Board:
        """An idle claim counts as free only if it was a run's: a session that the user left open keeps its task."""
        query = {"project": project, "status": {"$in": ["todo", "doing", "review"]}}
        rows = store.collection("tasks").find(query).sort([("priority", 1), ("number", 1)])
        free = [task for task in rows if not task["claim"] or (expired(task) and task["claim"]["run"])]
        wanted = sorted({number for task in free for number in task["depends_on"]})
        return cls(free, set(unfinished(store, project, wanted)))

    def dependent(self) -> list[dict]:
        """Tasks that wait for others."""
        return [task for task in self.free if self.undone & set(task["depends_on"])]

    def candidates(self) -> list[dict]:
        """What a run may start, best first: reviews, then approved plans and returned work, then new tasks. Only tasks
        with the ship gate: the others would count as done without a pull request that the user merges."""

        def order(task: dict) -> int:
            if task["status"] == "review":
                return 0
            return 1 if task["commit"] or task["plan"]["approved_rev"] or task["review"]["last"] else 2

        waiting = self.dependent()
        return sorted((t for t in self.free if t["gates"]["ship"] and t not in waiting), key=order)


def _waiting(store: Store, project: str) -> dict[str, list[str]]:
    """The tasks a run can't start now, by reason. Only reasons that apply."""
    board = Board.read(store, project)
    owner = {"project": project, "status": {"$in": ["approval", "ship", "blocked"]}}
    groups = {
        "for a free worker": board.candidates(),
        "for other tasks": board.dependent(),
        "for the user": list(store.collection("tasks").find(owner).sort("number", 1)),
        "not for runs, no ship gate": [task for task in board.free if not task["gates"]["ship"]],
    }
    return {why: [f"T{task['number']}" for task in group] for why, group in groups.items() if group}

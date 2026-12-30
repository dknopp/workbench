"""Feature branches: tasks that are planned together land on one branch as they finish, so that what depends on them can go
on without the user. The feature's last task brings that branch to the user as one pull request.

A task lands by a plain push of the exact commit that its checks passed on. The remote refuses that push if another task
landed meanwhile, so the branch only ever holds states that were checked as a whole."""

from __future__ import annotations

import contextlib
import re
from pathlib import Path

from workbench import gitops
from workbench.config import FEATURES, Config
from workbench.exceptions import WorkbenchError
from workbench.store import Store
from workbench.tasks.common import move

MAX_NAME = 40  # characters
CLOSED = ("done", "dropped")


def branch_name(name: str) -> str:
    """The branch of the feature with this name, or "" without one."""
    if not name.strip():
        return ""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower().removeprefix(FEATURES)).strip("-")[:MAX_NAME].rstrip("-")
    if not slug:
        raise WorkbenchError(f"the feature's name {name!r} needs letters or digits")
    return FEATURES + slug


def base_of(settings: Config, task: dict) -> str:
    """The branch that the task's work starts from and goes to."""
    return task.get("feature") or settings.base


def shipper(store: Store, project: str, feature: str) -> dict | None:
    """The task that brings a feature to the user."""
    return store.collection("tasks").find_one({"project": project, "ships": feature})


def landed(store: Store, task: dict) -> list[dict]:
    """The tasks whose work is on the feature that this task ships. Empty for every other task."""
    if not task.get("ships"):
        return []
    query = {"project": task["project"], "feature": task["ships"], "status": "done"}
    return list(store.collection("tasks").find(query).sort("number", 1))


def dependency_problem(store: Store, settings: Config, feature: str, number: int) -> str | None:
    """Why a task of `feature` ("" for none) can't depend on this existing one, or None. Done must mean that the work is
    where the new task starts."""
    task = store.collection("tasks").find_one({"project": settings.project, "number": number}) or {}
    theirs = task.get("feature") or ""
    if theirs == feature and theirs:
        return None
    if theirs:
        last = shipper(store, settings.project, theirs)
        if last and last["status"] != "done":
            return f"T{number} only lands on {theirs}. Depend on T{last['number']}, which ships that feature"
    if feature and task.get("status") not in CLOSED:
        return f"T{number} isn't part of {feature} and isn't done, so its work won't be on that branch"
    return None


def outside(store: Store, task: dict) -> list[int]:
    """The dependencies of a feature's task that aren't part of the feature. Their work is on the base branch, and the
    feature's branch may be older than that. Empty for every other task."""
    if not task.get("feature"):
        return []
    inside = {"project": task["project"], "number": {"$in": task["depends_on"]}, "feature": task["feature"]}
    numbers = {other["number"] for other in store.collection("tasks").find(inside, {"number": 1})}
    return [number for number in task["depends_on"] if number not in numbers]


def only_landing_left(task: dict) -> bool:
    """Whether the task's work passed review, but other work landed first."""
    last = task["review"]["last"]
    return bool(task.get("feature") and last and last["verdict"] == "pass")


def join(store: Store, settings: Config, feature: str, numbers: list[int]) -> bool:
    """Let the task that ships an existing feature wait for these new ones too. False: the feature is new."""
    last = shipper(store, settings.project, feature)
    if last is None:
        return False
    query = {"_id": last["_id"], "status": "todo", "claim": None}
    change = {"$addToSet": {"depends_on": {"$each": numbers}}, "$inc": {"rev": 1}}
    if store.collection("tasks").update_one(query, change).modified_count:
        return True
    now = store.collection("tasks").find_one({"_id": last["_id"]})
    send_back = ", or have the user send it back first" if now["status"] not in CLOSED else ""
    raise WorkbenchError(
        f"T{last['number']}, which ships {feature}, is already {now['status']}. Use another feature name{send_back}"
    )


def leave(store: Store, task: dict) -> dict | None:
    """A dropped task no longer holds up its feature. If it was the last one, there is nothing to ship, so the task that
    ships the feature is dropped too, and returned."""
    if not task.get("feature"):
        return None
    last = store.collection("tasks").find_one_and_update(
        {"project": task["project"], "ships": task["feature"], "status": "todo"},
        {"$pull": {"depends_on": task["number"]}, "$inc": {"rev": 1}},
        return_document=True,
    )
    if not last or last["depends_on"]:
        return None
    with contextlib.suppress(WorkbenchError):  # a new task joined the feature meanwhile, so there is something to ship
        return move(store, last, "dropped", event="drop", only_if={"depends_on": []})
    return None


def ship_spec(name: str, feature: str, base: str) -> dict:
    """The task that ends a feature. It waits for all others."""
    return {
        "title": f"Ship {' '.join(name.split())}",
        "description": (
            f"The other tasks of this feature have landed on {feature}. Bring that branch to the user as one pull request "
            f"into {base}. Your checkout holds {feature} with the newest {base} merged in.\n\n"
            "Read the whole change once, and fix only what doesn't fit together: duplicated helpers, names that disagree, "
            "leftovers. Don't add features.\n\n"
            "The pull request's text: what the feature does, then one line per task with its pull request, then everything "
            "that the user still has to check. The brief lists the tasks and those checks."
        ),
        "criteria": [
            f"The approved checks pass on {feature} with the newest {base} merged in",
            "The pull request's text lists every landed task with its pull request, and everything the user must check",
        ],
        "depends_on": [],
        "ref": "",
        "priority": 2,
        "gates": {"approval": False, "ship": True},
        "model": None,
    }


def behind(feature: str) -> str:
    """What a worker does when another task landed first."""
    return (
        f"other work landed on {feature} meanwhile: `git fetch origin {feature}`, `git merge FETCH_HEAD`, resolve "
        "conflicts if there are any, commit, then task_verify, a checkpoint and task_finish again"
    )


def passed_unchanged(task: dict, cwd: Path) -> bool:
    """Whether HEAD is the commit that passed review, with nothing but a merge of the feature that git made by itself. Then
    it needn't be reviewed again."""
    if not only_landing_left(task):
        return False
    return gitops.is_plain_merge(cwd, task["review"]["last"]["commit"], gitops.fetch(cwd, task["feature"]))

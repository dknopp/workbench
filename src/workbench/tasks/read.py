"""Lists of tasks: open ones, those that wait for others, and those that can be claimed."""

from __future__ import annotations

from workbench.store import Store
from workbench.tasks.common import expired
from workbench.tasks.constants import OPEN


def listing(store: Store, project: str, statuses: tuple[str, ...] = OPEN) -> list[dict]:
    """Tasks with these statuses, most urgent first, with the fields that lists need."""
    fields = dict.fromkeys(
        (
            "number",
            "title",
            "status",
            "priority",
            "depends_on",
            "claim",
            "criteria",
            "branch",
            "blocked_reason",
            "pr_url",
            "tracker",
        ),
        1,
    )
    query = {"project": project, "status": {"$in": list(statuses)}}
    return list(store.collection("tasks").find(query, fields).sort([("priority", 1), ("number", 1)]))


def unfinished(store: Store, project: str, numbers: list[int]) -> list[int]:
    """Which of these tasks aren't done."""
    done = {
        t["number"]
        for t in store.collection("tasks").find(
            {"project": project, "number": {"$in": numbers}, "status": "done"}, {"number": 1}
        )
    }
    return [n for n in numbers if n not in done]


def ready(store: Store, project: str) -> list[dict]:
    """Tasks that can be claimed now, best first: waiting, or abandoned by a holder whose claim ran out."""
    out = [t for t in listing(store, project, ("todo", "doing")) if t["status"] == "todo" or expired(t)]
    waiting = set(unfinished(store, project, sorted({d for t in out for d in t["depends_on"]})))
    return [t for t in out if not waiting & set(t["depends_on"])]


def ready_after(store: Store, project: str, number: int) -> list[dict]:
    """The tasks that become ready once T{n} is done."""
    return [
        t
        for t in listing(store, project, ("todo",))
        if number in t["depends_on"] and unfinished(store, project, t["depends_on"]) in ([number], [])
    ]

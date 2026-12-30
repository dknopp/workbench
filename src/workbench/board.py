"""A run's tasks as cards for a task board. Plain facts, for any page or tool that can show them; nothing here knows one."""

from __future__ import annotations

import re

from workbench import tasks
from workbench.store import Store

SUMMARY_SHOWN = 160  # characters
PLACES = {  # status: lane, and what to notice
    "todo": ("todo", ""),
    "doing": ("doing", ""),
    "review": ("doing", "Waits for a reviewer"),  # an agent's review: nothing for the user yet
    "blocked": ("blocked", "Needs an answer"),
    "approval": ("review", "Plan to approve"),
    "ship": ("review", "Ready to merge"),
    "done": ("done", ""),
    "dropped": ("done", "Dropped"),
}


def cards(store: Store, run: dict) -> list[dict]:
    """The open tasks, and those that the run worked on or that were closed since it started. Tasks whose plan
    the user approves come first, because a display may show only the first cards of a lane. The order never changes during
    a run, and new tasks come at the end, so a card keeps its position."""
    project = run["project"]
    worked_on = store.collection("events").distinct("task", {"project": project, "run": run["name"]})
    shown = [
        {"status": {"$in": list(tasks.OPEN)}},
        {"number": {"$in": worked_on}},
        {"updated": {"$gte": run["started"]}},
    ]
    found = store.collection("tasks").find({"project": project, "$or": shown})
    rows = sorted(found, key=lambda task: _place(task, run["started"]))
    undone = set(tasks.unfinished(store, project, sorted({number for task in rows for number in task["depends_on"]})))
    return [_card(task, sorted(undone & set(task["depends_on"]))) for task in rows]


def changed(store: Store, run: dict, ended: list[str], started: list[str]) -> list[dict]:
    """The cards of jobs that ended and of tasks that started, each with its position among all cards."""
    query = {"project": run["project"], "run": run["name"], "event": "claimed", "job": {"$in": ended}}
    names = {f"T{number}" for number in store.collection("events").distinct("task", query)} | set(started)
    return [{"position": i, **card} for i, card in enumerate(cards(store, run)) if card["key"] in names]


def _place(task: dict, started: float) -> tuple[bool, bool, int]:
    """The sort key. Only what is fixed once a task exists: a status would move cards around."""
    new = task["created"] > started
    return new, not new and not task["gates"]["approval"], task["number"]


def _card(task: dict, waits_for: list[int]) -> dict:
    lane, tag = PLACES[task["status"]]
    if task["status"] == "review" and task["claim"]:
        tag = "Agent reviewing"
    if task["status"] == "done" and task.get("feature"):
        tag = "On the feature branch"
    card = {"key": f"T{task['number']}", "title": task["title"], "lane": lane, "tag": tag}
    return {**card, "summary": _summary(task, waits_for), "links": _links(task)}


def _summary(task: dict, waits_for: list[int]) -> str:
    if task["status"] == "todo" and waits_for:
        return f"Waits for {', '.join(f'T{number}' for number in waits_for)}."
    if task["status"] == "blocked":
        return _short(task["blocked_reason"])
    result = (task.get("finished") or {}).get("summary") if task["status"] in ("review", "ship", "done") else ""
    return _short(result or task["description"])


def _short(text: str | None) -> str:
    """The first sentence, cut if it is long."""
    sentence = re.split(r"(?<=[.!?])\s|\n", (text or "").strip(), maxsplit=1)[0]
    return sentence if len(sentence) <= SUMMARY_SHOWN else sentence[: SUMMARY_SHOWN - 1].rstrip() + "…"


def _links(task: dict) -> list[dict]:
    links, ticket = [], task.get("tracker") or {}
    if task["pr_url"]:
        number = task["pr_url"].rstrip("/").rpartition("/")[2]
        links.append({"label": f"PR {number}" if number.isdigit() else "Pull request", "url": task["pr_url"]})
    if ticket.get("url"):
        key = ticket["key"]
        links.append({"label": f"Issue {key}" if key.isdigit() else key, "url": ticket["url"]})
    return links

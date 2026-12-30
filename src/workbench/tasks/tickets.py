"""The ticket updates that an unattended run may post without asking: "in progress" and the link to the pull request. Only
if the project opted in. Everything else that a ticket needs waits for /workbench:review."""

from __future__ import annotations

from workbench.config import Config
from workbench.store import Store

IN_PROGRESS = "in progress"
SIGNATURE = "Posted by Claude on behalf of <user>"  # the dispatcher fills in the user's name in that tracker


def due(store: Store, settings: Config, run: str) -> list[dict]:
    """The posts that this run's tasks need now. Each is handed out once, so that a ticket never gets the same one twice."""
    if not settings.ticket_posts:
        return []
    events = store.collection("events").find({"project": settings.project, "run": run, "event": "claimed"})
    linked = {
        "project": settings.project,
        "number": {"$in": sorted({event["task"] for event in events})},
        "tracker.key": {"$exists": True},
    }
    posts = []
    for task in store.collection("tasks").find(linked).sort("number", 1):
        ticket = {field: task["tracker"][field] for field in ("vendor", "key", "url")}
        about = {"task": f"T{task['number']}", "ticket": ticket}
        if task["status"] == "doing" and _take(store, task, IN_PROGRESS):
            posts.append({**about, "status": IN_PROGRESS})
        link = task["pr_url"]
        shown = ("review", "ship", "done") if task.get("feature") else ("review", "ship")
        if link and task["status"] in shown and _take(store, task, link):
            posts.append({**about, "comment": f"Pull request: {link}\n\n{SIGNATURE}"})
    return posts


def _take(store: Store, task: dict, post: str) -> bool:
    """Mark a post as handed out. False if it already was, or if the task has another ticket by now."""
    query = {"_id": task["_id"], "tracker.key": task["tracker"]["key"], "tracker.posted": {"$ne": post}}
    return store.collection("tasks").update_one(query, {"$push": {"tracker.posted": post}}).modified_count == 1

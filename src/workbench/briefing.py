"""What a new session should know about the project's tasks, for the SessionStart hook."""

from __future__ import annotations

from pathlib import Path

from workbench import config, tasks, views
from workbench.config import Config
from workbench.store import Store

LESSONS_SHOWN = 3


def names(rows: list[dict], limit: int = 6) -> str:
    """Tasks as `T1 "title"`, cut after `limit`."""
    return ", ".join(f'T{task["number"]} "{task["title"][:50]}"' for task in rows[:limit]) + (
        f" and {len(rows) - limit} more" if len(rows) > limit else ""
    )


def session_lines(store: Store, settings: Config, session: str, top: Path, head: str) -> list[str]:
    """The session's own tasks, everyone else's, the checks and the most used lessons."""
    rows = tasks.listing(store, settings.project)
    mine = [task for task in rows if task["claim"] and task["claim"]["holder"] == session]
    # After /clear or in a new session the id is new, but the work in this checkout is probably the same
    here = config.norm(top)
    near = [
        task
        for task in rows
        if task["claim"]
        and task not in mine
        and task["claim"]["worktree"]
        and config.norm(task["claim"]["worktree"]) == here
    ]
    lines = []
    for task in mine:
        lines += ["Yours: " + views.line(task), *_last_note(store, settings.project, task, head)]
    for task in near:
        lines += ["Claimed in this checkout by an earlier or parallel session: " + views.line(task)]
        lines += _last_note(store, settings.project, task, head)
    if near:
        lines.append("  To continue one of those here, confirm with the user, then task_claim with take_over=true.")
    lines += _other_tasks(rows, tasks.ready(store, settings.project), mine + near)
    if settings.checks:
        lines.append("Checks: " + "; ".join(settings.checks))
    return lines + _lessons(store, settings.project)


def _last_note(store: Store, project: str, task: dict, head: str) -> list[str]:
    notes = store.notes(project, task["number"], 1, ("progress", "decision"))
    if not notes:
        return []
    lines = ["  Last note: " + views.note_line(notes[0], 600)]
    if notes[0].get("commit") and notes[0]["commit"] != head:
        lines.append(f"  HEAD has moved since that note (now {head[:7]})")
    return lines


def _other_tasks(rows: list[dict], ready: list[dict], shown: list[dict]) -> list[str]:
    def having(status: str) -> list[dict]:
        return [task for task in rows if task["status"] == status]

    groups = {
        "In progress elsewhere": [t for t in having("doing") if t not in shown and not tasks.expired(t)],
        "Ready": [task for task in ready if task not in shown],
        "Waiting for the user to approve": having("approval"),
        "Waiting for the user to ship": having("ship"),
        "Blocked, needs the user": having("blocked"),
    }
    return [f"{label}: {names(group)}" for label, group in groups.items() if group]


def _lessons(store: Store, project: str) -> list[str]:
    lessons = store.collection("memories").find({"project": project, "kind": {"$ne": "harness"}}, {"vec": 0})
    top = sorted(lessons, key=lambda lesson: -(lesson.get("uses", 1) + lesson.get("recalled", 0)))[:LESSONS_SHOWN]
    return ["Lessons (hints; check them against the code):", *(f"- {m['text']}" for m in top)] if top else []

"""What an unattended run achieved, for the user. Built from the events that carry the run's name, so a run that crosses
midnight or a restart still gives one complete summary."""

from __future__ import annotations

import time

from workbench import tasks, views
from workbench.config import HOUR
from workbench.store import Store

LESSONS_SHOWN = 10
REASON_SHOWN = 400  # characters


def text(store: Store, run: dict) -> str:
    """The whole summary. Sections with nothing in them are left out."""
    project = run["project"]
    events = list(store.collection("events").find({"project": project, "run": run["name"]}).sort("at", 1))
    numbers = sorted({event["task"] for event in events if event["task"]})
    touched = [tasks.get(store, project, number) for number in numbers]
    sections = {
        "Needs you": _needs_user(store, project, touched),
        "Finished": [
            f"{views.line(t)} {t['pr_url'] or ''}".strip() for t in touched if t["status"] in ("ship", "done")
        ],
        "Still in progress: the next run continues these": [
            views.line(t) for t in touched if t["status"] in ("todo", "doing", "review")
        ],
        "Problems": _problems(events),
        "Lessons": _lessons(store, run, numbers),
        "Cost": [_cost(events)],
    }
    parts = [_heading(run)]
    parts += [f"## {title}\n" + "\n".join(f"- {row}" for row in rows) for title, rows in sections.items() if rows]
    return "\n\n".join(parts)


def _heading(run: dict) -> str:
    end = run.get("ended") or time.time()
    clock = "%a %H:%M"
    when = f"{time.strftime(clock, time.localtime(run['started']))} to {time.strftime(clock, time.localtime(end))}"
    why = f"Ended because {run['why']}." if run.get("why") else "Still going."
    return f"# Run {run['name']}: {(end - run['started']) / HOUR:.1f} h, {run['workers']} workers ({when})\n{why}"


def _needs_user(store: Store, project: str, touched: list[dict]) -> list[str]:
    return [row for task in touched for row in _decisions(store, task)] + _held_up(store, project)


def _decisions(store: Store, task: dict) -> list[str]:
    """What the user has to do about one task."""
    name = f'T{task["number"]} "{task["title"]}"'
    if task["status"] == "approval":
        return [f"{name}: approve or reject its plan"]
    if task["status"] == "blocked":
        return [f"{name}: blocked. {(task['blocked_reason'] or '')[:REASON_SHOWN]}"]
    if task["status"] != "ship":
        return []
    parts = tasks.landed(store, task)
    names = ", ".join(f"T{part['number']}" for part in parts)
    return [
        f"{name}: merge {task['pr_url']}" + (f" (with {names})" if names else ""),
        *(f"T{t['number']}: check yourself: {check}" for t in [*parts, task] for check in views.owner_checks(t)),
    ]


def _held_up(store: Store, project: str) -> list[str]:
    """The tasks that wait for the user to ship others."""
    unshipped = {task["number"] for task in tasks.listing(store, project, ("ship",))}
    waiting = [
        (t["number"], sorted(unshipped & set(t["depends_on"]))) for t in tasks.listing(store, project, ("todo",))
    ]
    return [
        f"T{number} can't start until you have shipped {', '.join(f'T{n}' for n in after)}"
        for number, after in waiting
        if after
    ]


def _problems(events: list[dict]) -> list[str]:
    kinds = {
        "abandoned": "an agent ended without submitting",
        "failed checks": "the checks failed",
        "changes asked": "a review asked for changes",
    }
    counts: dict[tuple[int, str], int] = {}
    for event in events:
        kind = event["event"]
        if kind == "verified" and not event["passed"]:
            kind = "failed checks"
        if kind == "reviewed" and event["to"] in ("todo", "blocked"):
            kind = "changes asked"
        if kind in kinds:
            counts[event["task"], kind] = counts.get((event["task"], kind), 0) + 1
    return [f"T{task}: {kinds[kind]}" + (f", {n} times" if n > 1 else "") for (task, kind), n in sorted(counts.items())]


def _lessons(store: Store, run: dict, numbers: list[int]) -> list[str]:
    made = {"$gte": run["started"], "$lte": run.get("ended") or time.time()}
    query = {"project": run["project"], "task": {"$in": numbers}, "at": made}
    return [m["text"] for m in store.collection("memories").find(query, {"text": 1}).sort("at", 1).limit(LESSONS_SHOWN)]


def _cost(events: list[dict]) -> str:
    jobs = {event["job"] for event in events if event["event"] == "claimed"}
    tokens = {event["job"]: event["tokens"] for event in events if event["event"] == "usage"}
    missing = len(jobs - tokens.keys())
    return f"{sum(tokens.values()):,} tokens in {len(jobs)} jobs" + (
        f". PARTIAL: {missing} of them didn't report theirs" if missing else ""
    )

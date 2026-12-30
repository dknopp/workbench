"""How tasks and notes read: the brief for one task, the board of all of them, and one-line forms."""

from __future__ import annotations

from workbench import memory, tasks
from workbench.config import Config, ago
from workbench.exceptions import WorkbenchError
from workbench.store import Store
from workbench.tasks.review import lines as finding_lines

MAX_BRIEF = 24000  # characters


def line(task: dict) -> str:
    """A task in one line."""
    met = sum(bool(c["met"]) for c in task["criteria"])
    return f'T{task["number"]} "{task["title"]}" ({task["status"]}' + (
        f", {met} of {len(task['criteria'])} criteria met)" if met else ")"
    )


def ticket(task: dict) -> str:
    """The task's ticket in another system, or ""."""
    link = task.get("tracker")
    return " ".join(["ticket", link["vendor"], link["key"], link["url"]]).strip() if link else ""


def _ticket_rule(settings: Config, task: dict) -> str:
    """Who updates the task's ticket, for whoever has the task open."""
    if task["claim"] and task["claim"]["run"]:
        return "which others update: don't post to it, and don't name it in commits or the pull request"
    asks = (
        "status and pull request link without asking, the rest only after a yes"
        if settings.ticket_posts
        else "ask first"
    )
    return f"kept up to date with /workbench:ticket-updates ({asks})"


def note_line(note: dict, limit: int = 1200) -> str:
    """A note in one line: kind, age, commit and text."""
    text = note["text"] if len(note["text"]) <= limit else note["text"][:limit] + "… (cut; use search for more)"
    return (
        f"{note['kind']}, {ago(note['at'])}" + (f", {note['commit'][:7]}" if note.get("commit") else "") + f": {text}"
    )


def returned(task: dict) -> str:
    """What the latest review means for whoever works on the task now, or ""."""
    last = task["review"]["last"]
    if tasks.only_landing_left(task) and task["status"] == "doing":
        return (
            f"## Review of {last['commit'][:7]}: passed\nOnly the landing is left: merge {task['feature']} in, verify, "
            "checkpoint and finish. If git merges it by itself and you change nothing else, there is no second review."
        )
    if not last or last["verdict"] != "changes":
        return ""
    return (
        f"## Review of {last['commit'][:7]}: changes asked. Fix these first\n{last['summary'][:1000]}\n"
        + finding_lines(last["findings"])[:5000]
    )


def owner_checks(task: dict) -> list[str]:
    """The criteria that only the user can check, and how."""
    return [f"{c['text']} ({c['evidence']})" for c in task["criteria"] if c["evidence"] and not c["met"]]


def _on_branch(store: Store, task: dict) -> str:
    """For the task that ships a feature: what has landed on it, or ""."""
    rows = []
    for part in tasks.landed(store, task):
        result = " ".join((part.get("finished") or {}).get("summary", "").split())[:300]
        rows.append(f'- T{part["number"]} "{part["title"]}" {part["pr_url"] or ""}: {result}')
        rows += [f"  for the user to check: {check}" for check in owner_checks(part)]
    return f"## On {task['ships']}\n" + "\n".join(rows)[:6000] if rows else ""


def brief(store: Store, settings: Config, task: dict) -> str:
    """Everything needed to work on one task, within about 6,000 tokens."""
    number, plan = task["number"], task["plan"]
    outside = [] if tasks.only_landing_left(task) else tasks.outside(store, task)
    criteria = [
        f"- {c['id']}: {c['text']}"
        + (f"\n  {'met' if c['met'] else 'for the user to check'}: {c['evidence']}" if c["evidence"] else "")
        for c in task["criteria"]
    ]
    parts = [
        f"# {line(task)}\nBranch {task['branch']}; gates: {', '.join(g for g, on in task['gates'].items() if on) or 'none'}"
        + (f"; lands on {task['feature']}, so start from that branch" if task.get("feature") else "")
        + (f" with the newest {settings.base} merged in, for {', '.join(f'T{n}' for n in outside)}" if outside else "")
        + (f"; PR {task['pr_url']}" if task["pr_url"] else "")
        + (f"; {ticket(task)}, {_ticket_rule(settings, task)}" if task.get("tracker") else "")
    ]
    if task["blocked_reason"]:
        parts.append(f"BLOCKED: {task['blocked_reason']}")
    parts.append(returned(task))
    if task["depends_on"]:
        left = tasks.unfinished(store, settings.project, task["depends_on"])
        parts.append("Depends on " + ", ".join(f"T{d}{' (not done)' if d in left else ''}" for d in task["depends_on"]))
    parts += [
        "## Criteria (fixed; propose a plan or block if one is wrong)\n" + "\n".join(criteria),
        "## Description\n" + (task["description"][:6000] or "(none)"),
        _on_branch(store, task),
    ]
    if plan["text"]:
        state = "approved" if plan["approved_rev"] == plan["rev"] else "NOT approved"
        parts.append(f"## Plan {plan['rev']} ({state})\n{plan['text'][:6000]}")
    elif task["gates"]["approval"]:
        parts.append("## Plan\nNone yet. This task needs one approved first: task_update with action=propose.")
    if notes := store.notes(settings.project, number, 6, ("progress", "decision", "review", "result")):
        parts.append("## Latest notes, newest first\n" + "\n".join("- " + note_line(x) for x in notes))
    if task["checks"]:
        parts.append(
            f"## Checks\n{'passed' if task['checks']['passed'] else 'FAILED'} on {task['checks']['commit'][:7]}"
        )
    try:
        parts.append(
            memory.recall(
                store,
                settings.project,
                f"{task['title']}\n{task['description'][:2000]}",
                limit=settings.memory["recall"],
                harness_limit=settings.memory["recall_harness"],
                share=settings.memory["share"],
            )
        )
    except WorkbenchError as error:
        parts.append(f"(no lessons: {error})")
    except Exception as error:  # noqa: BLE001 - memory trouble never blocks a task
        parts.append(f"(lessons are unavailable: {type(error).__name__})")
    text = "\n\n".join(p for p in parts if p)
    return text if len(text) <= MAX_BRIEF else text[:MAX_BRIEF] + "\n… (cut; use search for the rest)"


def board(store: Store, project: str) -> str:
    """Every open task by status, for `search` without a query."""
    can = {t["number"] for t in tasks.ready(store, project)}
    out = []
    for status in tasks.OPEN:
        rows = tasks.listing(store, project, (status,))
        if rows:
            out.append(
                f"{status}:\n"
                + "\n".join(
                    f"- {line(t)}"
                    + (" ready" if t["number"] in can else "")
                    + (
                        f" waits for {', '.join(f'T{d}' for d in t['depends_on'])}"
                        if status == "todo" and t["number"] not in can
                        else ""
                    )
                    + (f": {t['blocked_reason'][:200]}" if t["blocked_reason"] else "")
                    + (f" {t['pr_url']}" if t["pr_url"] else "")
                    + (f" ({ticket(t)})" if t.get("tracker") else "")
                    for t in rows
                )
            )
    done = list(store.collection("tasks").find({"project": project, "status": "done"}).sort("updated", -1).limit(5))
    if done:
        out.append("done lately:\n" + "\n".join(f"- {line(t)} {ago(t['updated'])}" for t in done))
    return "\n".join(out) or f"no tasks in {project} yet"

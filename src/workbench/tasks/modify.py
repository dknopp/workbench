"""What a session or the user does to a task: claim, link, update, finish and decide."""

from __future__ import annotations

import time
from pathlib import Path

from pymongo.errors import DuplicateKeyError

from workbench import config, gitops, memory
from workbench.config import Config
from workbench.exceptions import WorkbenchError
from workbench.store import Store
from workbench.tasks import features, runs
from workbench.tasks.check import Submission, submission_problems, with_evidence, work_problems
from workbench.tasks.common import add_note, branch_of, get, held, move, new_claim, touch
from workbench.tasks.constants import DECISIONS, MAX_NOTE, MAX_PLAN, NEEDS_TEXT
from workbench.tasks.read import ready_after, unfinished


def claim(store: Store, settings: Config, number: int, holder: str, worktree: str, take_over: bool = False) -> dict:  # noqa: PLR0913, PLR0917
    """Take a task, or continue one already held. Of two callers, one wins."""
    task = get(store, settings.project, number)
    if task["status"] == "doing" and task["claim"]["holder"] == holder:
        return touch(store, settings, task)
    if dependencies := unfinished(store, settings.project, task["depends_on"]):
        raise WorkbenchError(f"T{number} waits for " + ", ".join(f"T{d}" for d in dependencies) + " to be done")
    if task.get("feature") and worktree:
        gitops.ensure_branch(Path(worktree), task["feature"], settings.base)
    now = time.time()
    free = [{"status": "todo"}, {"status": "doing", "claim.expires": {"$lt": now}}]
    if take_over:  # from another session, never from an unattended run
        free.append({"status": "doing", "claim.run": None})
    new = store.collection("tasks").find_one_and_update(
        {"_id": task["_id"], "$or": free},
        {
            "$set": {
                "status": "doing",
                "updated": now,
                "claim": new_claim("work", holder, worktree, settings.leases["work"]),
            },
            "$inc": {"rev": 1},
        },
        return_document=True,
    )
    if new is None:
        task = get(store, settings.project, number)
        why = f"T{number} is {task['status']}"
        if task["status"] == "doing":
            why = (
                f"T{number} is claimed by another session, last active {config.ago(task['updated'])}. If the user says that session "
                "is finished, call task_claim with take_over=true"
            )
        raise WorkbenchError(why)
    store.event(settings.project, "claimed", number, took_over=take_over and task["status"] == "doing")
    return new


def link(store: Store, settings: Config, number: int, ticket: dict | None) -> str:
    """Tie a task to its ticket in another system, or untie it. A ticket belongs to one task at most."""
    task = get(store, settings.project, number)
    old = task.get("tracker") or {}
    if ticket and "posted" in old and (old["vendor"], old["key"]) == (ticket["vendor"], ticket["key"]):
        ticket = {**ticket, "posted": old["posted"]}  # the same ticket again: remember what a run already posted there
    change = {"$set": {"tracker": ticket}} if ticket else {"$unset": {"tracker": ""}}
    try:
        store.collection("tasks").update_one({"_id": task["_id"]}, change)
    except DuplicateKeyError:
        query = {"project": settings.project, "tracker.vendor": ticket["vendor"], "tracker.key": ticket["key"]}
        other = store.collection("tasks").find_one(query)
        raise WorkbenchError(
            f"{ticket['vendor']} {ticket['key']} is already linked to " + (f"T{other['number']}" if other else "a task")
        ) from None
    store.event(settings.project, "linked" if ticket else "unlinked", number)
    return f"T{number} is linked to {ticket['vendor']} {ticket['key']}" if ticket else f"T{number} has no ticket now"


def update(  # noqa: PLR0913, PLR0917
    store: Store,
    settings: Config,
    number: int,
    holder: str,
    cwd: Path,
    action: str,
    text: str,
    criteria: list[dict],
    checkpoint: bool,
) -> str:
    """Record progress, evidence or a plan, or hand the task back, as `action` says."""
    task = held(store, settings, number, holder)
    if not text.strip():
        raise WorkbenchError("text is empty")
    met, unknown = with_evidence(task, criteria)
    if unknown:
        raise WorkbenchError(f"T{number} has no criterion {', '.join(unknown)}")
    head, branch, said = gitops.head(cwd), branch_of(task, cwd), []
    protected = {settings.base, features.base_of(settings, task)}
    if checkpoint:
        gitops.push(cwd, branch, *protected)
        said.append(f"pushed {branch}")
        if files := gitops.dirty(cwd):
            said.append(f"not included, because uncommitted: {gitops.describe_dirty(files)}")
    task = touch(
        store, settings, task, criteria=met, commit=head, **({"branch": branch} if branch not in protected else {})
    )
    token, where = task["claim"]["token"], {"branch": branch, "commit": head}
    if action == "propose":
        rev = task["plan"]["rev"] + 1
        move(
            store,
            task,
            "approval",
            token=token,
            event="proposed",
            plan={"text": text.strip()[:MAX_PLAN], "approved_at": None, "approved_rev": None, "rev": rev},
        )
        add_note(store, settings.project, number, "plan", text, **where)
        return "; ".join([f"T{number}: plan {rev} is waiting for the user's approval. Your claim has ended", *said])
    add_note(store, settings.project, number, "progress" if action == "progress" else "decision", text, **where)
    if action == "block":
        move(store, task, "blocked", token=token, blocked_reason=text.strip()[:MAX_NOTE])
        return "; ".join([f"T{number} is blocked until the user decides", *said])
    if action == "release" and task["claim"]["run"]:
        runs.release(store, task)
        now = get(store, settings.project, number)["status"]
        return "; ".join([f"T{number} is no longer yours, and now {now}; its notes are kept", *said])
    if action == "release":
        move(store, task, "todo", token=token, event="released")
        return "; ".join([f"T{number} is released; its branch and notes are kept", *said])
    store.event(settings.project, action, number, task["claim"]["run"])
    return "; ".join([f"T{number}: {action} saved ({sum(c['met'] for c in met)} of {len(met)} criteria met)", *said])


def finish(  # noqa: PLR0913, PLR0917
    store: Store, settings: Config, number: int, holder: str, cwd: Path, submission: Submission
) -> str:
    """Close a task if everything it needs is there; otherwise the error lists all that is missing."""
    before = get(store, settings.project, number)
    last = before.get("finished") if not before["claim"] and before["status"] in ("review", "ship", "done") else None
    if last and last["holder"] == holder:
        return last["result"]
    task = held(store, settings, number, holder, "work")
    met, unknown = with_evidence(task, submission.criteria)
    link_to_pr = {"pr_url": submission.pr_url} if submission.pr_url else {}
    task = touch(store, settings, task, criteria=met, **link_to_pr)
    head, gates, token = gitops.head(cwd), task["gates"], task["claim"]["token"]
    missing = [f"there is no criterion {name}" for name in unknown]
    missing += submission_problems(task, submission) + work_problems(store, settings, task, cwd, head)
    target = "review" if gates["review"] else "ship" if gates["ship"] else "done"
    if feature := task.get("feature"):
        if not missing and features.passed_unchanged(task, cwd):
            target = "done"
        if not missing and target == "done" and not gitops.land(cwd, feature):
            missing.append(features.behind(feature))
    if missing:
        raise WorkbenchError(f"T{number} isn't finished yet:\n" + "\n".join(f"- {problem}" for problem in missing))

    lessons = save_lessons(store, settings, number, submission.lessons, submission.quirks)
    result = _finished_message(store, task, target, lessons or "no lessons saved")
    summary = submission.summary.strip()
    finished = {"token": token, "holder": holder, "result": result, "summary": summary[:MAX_NOTE]}
    move(store, task, target, token=token, event="finished", commit=head, finished=finished, failed=None)
    branch = branch_of(task, cwd)
    add_note(store, settings.project, number, "result", summary, branch=branch, commit=head)
    return result


def _finished_message(store: Store, task: dict, target: str, lessons: str) -> str:
    """What the session should know after finishing: the new state, and what others still have to do."""
    state = {"review": "waiting for review", "ship": "ready for the user to ship"}.get(target, "done")
    if target == "done" and task.get("feature"):
        state = f"done: it landed on {task['feature']}"
    said = [f"T{task['number']} is {state}"]
    if unmet := [c["id"] for c in task["criteria"] if not c["met"]]:
        said.append(f"the user still has to check {', '.join(unmet)}")
    if target == "done" and (unblocked := ready_after(store, task["project"], task["number"])):
        said.append("now ready: " + ", ".join(f"T{other['number']}" for other in unblocked))
    said.append(lessons)
    if (ticket := task.get("tracker")) and not task["claim"]["run"]:  # a run leaves tickets to others
        said.append(
            f"its ticket, {ticket['vendor']} {ticket['key']}, may need an update: see /workbench:ticket-updates"
        )
    return "; ".join(said)


def save_lessons(store: Store, settings: Config, number: int | None, lessons: list[str], quirks: list[str]) -> str:
    """Memory trouble is reported, but never fails the step that saves lessons."""
    saved = []
    try:
        for texts, kind, limit in ((lessons, "code", memory.MAX_LESSONS), (quirks, "harness", memory.MAX_QUIRKS)):
            options = memory.LessonOptions.from_settings(settings, kind, number)
            saved += memory.remember(store, settings.project, texts[:limit], options)
    except Exception as error:  # noqa: BLE001
        return f"lessons NOT saved ({type(error).__name__}: {str(error)[:120]})"
    merged = sum(s["merged"] for s in saved)
    return f"{len(saved)} lessons saved" + (f" ({merged} merged with existing ones)" if merged else "") if saved else ""


def decide(store: Store, settings: Config, number: int, decision: str, text: str) -> str:
    """The user's decisions. The guard hook asks the user before approve and drop."""
    task = get(store, settings.project, number)
    from_status, target = DECISIONS[decision]
    if from_status and task["status"] != from_status:
        raise WorkbenchError(f"T{number} is {task['status']}; {decision} is for tasks in {from_status}")
    if decision in NEEDS_TEXT and not text.strip():
        raise WorkbenchError(f"{decision} needs text: what should change?")
    fields: dict = {"blocked_reason": None, "failed": None}
    if decision == "approve":
        fields["plan"] = {**task["plan"], "approved_at": time.time(), "approved_rev": task["plan"]["rev"]}
    if decision in ("send_back", "unblock"):
        fields["review"] = {**task["review"], "rounds": 0}
    move(store, task, target, event=decision, **fields)
    shipper = features.leave(store, task) if decision == "drop" else None
    if text.strip():
        add_note(store, settings.project, number, "decision", f"The user's decision ({decision}): {text}")
    unblocked = ready_after(store, settings.project, number) if target == "done" else []
    said = [f"T{number} is {target}"]
    if shipper:
        said.append(f"so is T{shipper['number']}, because nothing is left to ship on {shipper['ships']}")
    if unblocked:
        said.append("now ready: " + ", ".join(f"T{other['number']}" for other in unblocked))
    return "; ".join(said)

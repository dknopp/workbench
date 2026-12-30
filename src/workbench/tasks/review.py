"""The result of a review: the work goes on to the user, or back to a worker with findings."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from workbench import gitops
from workbench.config import Config
from workbench.exceptions import WorkbenchError
from workbench.store import Store
from workbench.tasks.common import add_note, held, move
from workbench.tasks.constants import MAX_NOTE
from workbench.tasks.features import behind

SERIOUS = ("blocker", "major")
PLACE = re.compile(r".+:\d+")  # path:line


@dataclass(frozen=True)
class Review:
    """What a reviewer hands in with task_review."""

    verdict: str  # pass or changes
    summary: str
    findings: list[dict]

    def problems(self) -> list[str]:
        """What is missing or contradictory in it."""
        found, serious = [], [f for f in self.findings if f["severity"] in SERIOUS]
        if not self.summary.strip():
            found.append("summary is empty")
        if self.verdict == "pass" and serious:
            found.append("a pass can't have blocker or major findings: use verdict=changes")
        if self.verdict == "changes" and not serious:
            found.append("changes needs at least one blocker or major finding; minor ones alone are a pass")
        found += [f"give {f['text'][:60]!r} a place as path:line" for f in serious if not PLACE.fullmatch(f["where"])]
        return found


def lines(findings: list[dict]) -> str:
    """Findings, one per line."""
    return "\n".join(f"- {f['severity']}, {f['where'] or 'no place given'}: {f['text']}" for f in findings)


def review(store: Store, settings: Config, number: int, holder: str, cwd: Path, given: Review) -> str:  # noqa: PLR0913, PLR0917
    """Record a review of exactly the commit that is the head of the task's branch."""
    task = held(store, settings, number, holder, "review")
    head, problems = gitops.head(cwd), given.problems()
    if gitops.remote_head(cwd, task["branch"]) != head:
        problems.append(
            f"your checkout ({head[:7]}) isn't the head of {task['branch']}: fetch that branch, check it out detached "
            "and review what is new"
        )
    elif given.verdict == "pass" and (task["checks"] or {}).get("commit") != head:
        problems.append(f"the checks never ran on {head[:7]}, so it can't pass: ask for changes with that as a finding")
    if problems:
        raise WorkbenchError("the review isn't recorded:\n" + "\n".join(f"- {problem}" for problem in problems))

    rounds = task["review"]["rounds"] + (given.verdict == "changes")
    last = {"verdict": given.verdict, "commit": head, "summary": given.summary.strip(), "findings": given.findings}
    target, fields = _outcome(task, given, rounds, settings.review_rounds)
    late = given.verdict == "pass" and bool(task.get("feature")) and not gitops.land(cwd, task["feature"])
    if late:  # a worker merges the feature in; if git can do that by itself, there is no second review
        target = "todo"
    fields |= {"review": {"rounds": rounds, "last": {**last, "at": time.time()}}, "failed": None}
    move(store, task, target, token=task["claim"]["token"], event="reviewed", **fields)
    text = f"Review of {head[:7]}: {given.verdict}. {given.summary.strip()}\n{lines(given.findings)}"
    add_note(store, settings.project, number, "review", text, branch=task["branch"], commit=head)
    return f"T{number}: review recorded ({given.verdict}); it is now {target}" + (
        f", because {behind(task['feature']).partition(':')[0]}. A worker merges that in" if late else ""
    )


def _outcome(task: dict, given: Review, rounds: int, limit: int) -> tuple[str, dict]:
    if given.verdict == "pass":
        return ("ship" if task["gates"]["ship"] else "done"), {}
    if rounds < limit:
        return "todo", {}
    reason = f"{rounds} reviews in a row asked for changes. The latest: {given.summary.strip()}"
    return "blocked", {"blocked_reason": reason[:MAX_NOTE]}

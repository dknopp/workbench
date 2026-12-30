"""Running the project's checks, and what a task still lacks before it can be finished."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from workbench import gitops, memory
from workbench.config import Config
from workbench.exceptions import WorkbenchError
from workbench.store import Store
from workbench.tasks.common import branch_of, held, touch
from workbench.tasks.features import base_of, behind


def with_evidence(task: dict, results: list[dict]) -> tuple[list[dict], list[str]]:
    """The task's criteria with these results filled in, and the ids that don't exist. The text never changes."""
    given = {result["id"]: result for result in results}
    out = []
    for criterion in task["criteria"]:
        result = given.pop(criterion["id"], None)
        if result and result["evidence"].strip():
            shown = {"needs_owner": result["needs_owner"], "evidence": result["evidence"].strip()[:1000]}
            out.append({**criterion, "met": not result["needs_owner"], **shown})
        else:
            out.append(criterion)
    return out, sorted(given)


def checks_problem(store: Store, settings: Config) -> str | None:
    """Why the check commands may not run, or None."""
    if not settings.checks or (store.project(settings.project).get("checks") or {}).get("hash") == settings.checks_hash:
        return None
    return (
        "the check commands in .workbench.toml aren't the ones the user approved. Ask the user to run /workbench:setup, "
        "which shows them for approval"
    )


def verify(store: Store, settings: Config, number: int, holder: str, cwd: Path) -> str:
    """Run the approved checks on a clean commit and record the result, so the evidence belongs to that commit."""
    task = held(store, settings, number, holder, "work")
    if why := checks_problem(store, settings):
        raise WorkbenchError(why)
    if files := gitops.dirty(cwd):
        raise WorkbenchError(f"commit your work first. Uncommitted: {gitops.describe_dirty(files)}")
    head = gitops.head(cwd)
    results = [gitops.run_check(cwd, c, settings.check_timeout * 60) for c in settings.checks]
    # A long call moves to the background, so the caller may have gone on working meanwhile
    if gitops.head(cwd) != head or gitops.git(cwd, "status", "--porcelain", "--untracked-files=no"):
        raise WorkbenchError(
            "files changed while the checks ran, so the result doesn't count. Commit, run task_verify "
            "again, and leave the checkout alone until it answers."
        )
    failed = [r for r in results if r["exit"] != 0]
    touch(
        store,
        settings,
        task,
        commit=head,
        checks={
            "commit": head,
            "config_hash": settings.checks_hash,
            "passed": not failed,
            "results": results,
            "at": time.time(),
        },
    )
    seconds = sum(r["seconds"] for r in results)
    store.event(settings.project, "verified", number, task["claim"]["run"], passed=not failed, seconds=seconds)
    if not failed:
        return f"passed on {head[:7]}: " + (
            "; ".join(f"{r['command']} ({r['seconds']} s)" for r in results) or "no check commands are configured"
        )
    return "\n\n".join(
        [
            f"{len(failed)} of {len(results)} checks FAILED on {head[:7]}",
            *(f"$ {r['command']}  (exit {r['exit']}, {r['seconds']} s)\n{r['tail']}" for r in failed),
        ]
    )


def verification_problems(store: Store, settings: Config, checks: dict | None, head: str) -> list[str]:
    """Why the recorded check results don't cover HEAD under the approved commands."""
    found = []
    if not checks:
        found.append("the checks haven't run: call task_verify")
    elif checks["commit"] != head:
        found.append(f"the checks ran on {checks['commit'][:7]}, but HEAD is {head[:7]}: call task_verify again")
    elif not checks["passed"]:
        found.append("the checks failed: fix that and call task_verify again")
    if why := checks_problem(store, settings):
        found.append(why)
    elif checks and checks["config_hash"] != settings.checks_hash:
        found.append("the check commands have changed since the checks ran: call task_verify again")
    return found


@dataclass(frozen=True)
class Submission:
    """What a session hands in with task_finish."""

    summary: str
    criteria: list[dict]
    pr_url: str
    lessons: list[str]
    quirks: list[str]
    no_lessons_reason: str


def submission_problems(task: dict, submission: Submission) -> list[str]:
    """What the submission lacks. The task already has the submitted evidence."""
    found, plan = [], task["plan"]
    if not submission.summary.strip():
        found.append("summary is empty")
    if bare := [c for c in task["criteria"] if not c["evidence"]]:
        found.append(
            "no evidence for "
            + "; ".join(f"{c['id']} ({c['text']})" for c in bare)
            + ". Give evidence, or needs_owner=true with how the user can check it"
        )
    if task["gates"]["approval"] and (not plan["rev"] or plan["approved_rev"] != plan["rev"]):
        found.append("the plan isn't approved: call task_update with action=propose")
    learned = [text for text in submission.lessons + submission.quirks if len(memory.clean(text)) >= memory.MIN_LESSON]
    if not learned and not submission.no_lessons_reason.strip():
        found.append("give at least one lesson, or no_lessons_reason")
    return found


def work_problems(store: Store, settings: Config, task: dict, cwd: Path, head: str) -> list[str]:
    """What is wrong with the checkout: uncommitted files, the checks, and if it ends in one, the pull request."""
    found = []
    if files := gitops.dirty(cwd):
        found.append(f"the working tree isn't clean: {gitops.describe_dirty(files)}")
    found += verification_problems(store, settings, task["checks"], head)
    return found + (ship_problems(settings, task, cwd, head) if task["gates"]["ship"] or task.get("feature") else [])


def ship_problems(settings: Config, task: dict, cwd: Path, head: str) -> list[str]:
    """What still keeps the work from being a pull request that can be merged."""
    found, branch, base = [], branch_of(task, cwd), base_of(settings, task)
    if not task["pr_url"]:
        found.append(f"no pr_url: open a pull request into {base}")
    if gitops.remote_head(cwd, branch) != head:
        found.append(f"the pushed branch {branch} isn't at HEAD: call task_update with checkpoint=true")
    if task.get("feature"):
        if not gitops.can_land(cwd, base):
            found.append(behind(base))
    elif gitops.conflicts(cwd, base):
        found.append(f"the branch conflicts with {base}: fetch it, merge it in, resolve, commit and verify again")
    return found

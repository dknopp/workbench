"""The MCP server: twelve tools over the rules in workbench.tasks.

One process serves a session and all its subagents, and tools run in parallel threads. So nothing here changes the
working directory or keeps per-request state, and nothing prints to stdout, which carries the protocol. The server can't
tell its callers apart; the guard hook fills in `session` for main sessions and holds subagents to their own `worktree`.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field
from pymongo.errors import ConnectionFailure, ServerSelectionTimeoutError

from workbench import board, config, db, gitops, memory, stop_check, summary, views
from workbench import tasks as rules
from workbench.config import CONFIG, native
from workbench.exceptions import WorkbenchError
from workbench.store import Store, open_store

mcp = MCPServer(
    "workbench",
    instructions=(
        "Workbench is this machine's shared memory for coding work: tasks with evidence, notes and lessons. "
        "`worktree` is the absolute path of the checkout you are working in. Subagents must pass their own working directory. "
        "Main sessions can leave it out, unless the session was opened in a parent folder of the repository. "
        "`session` is filled in for you; leave it out."
    ),
)

Worktree = Annotated[str, Field(description="Absolute path of the checkout you work in")]
Session = Annotated[str, Field(description="Filled in automatically; leave it out")]
Task = Annotated[int | str, Field(description="Task number, like T12")]

_opening = threading.Lock()


@lru_cache(maxsize=1)
def _open() -> Store:
    opened = open_store()
    threading.Thread(target=_daily_backup, args=(opened,), daemon=True).start()
    return opened


def store() -> Store:
    """The process's one store, opened at the first call that needs it."""
    with _opening:
        return _open()


def _daily_backup(store: Store) -> None:
    with contextlib.suppress(Exception):  # a failed backup must not affect the session
        db.backup_if_due(store)


@dataclass
class Caller:
    """Who called a tool, and for which checkout."""

    store: Store
    settings: config.Config
    cwd: Path  # the top of the checkout the caller works in
    session: str  # "" for subagents

    @property
    def holder(self) -> str:
        """The name that claims are held under: the session, or a subagent's checkout."""
        return self.session or config.norm(self.cwd)

    def recorded(self) -> None:
        """Progress was saved, so the stop check needn't ask for it."""
        if self.session:
            with contextlib.suppress(Exception):
                stop_check.mark_recorded(self.session, self.cwd)


def caller(worktree: str, session: str) -> Caller:
    """Work out the caller from the two parameters that every tool takes."""
    if not worktree and not session:
        raise WorkbenchError(
            "Workbench's guard hook didn't identify this session. Pass `session`: the id in the first line "
            "of the Workbench context at the start of the session. Subagents pass `worktree` instead."
        )
    path = Path(native(worktree or os.environ.get("CLAUDE_PROJECT_DIR") or str(Path.cwd())))
    if not path.is_absolute() or not path.is_dir():
        raise WorkbenchError(f"worktree {worktree!r} must be the absolute path of an existing directory")
    if gitops.run(path, "rev-parse", "--git-dir").returncode != 0:
        found = sorted(f.parent.as_posix() for f in path.glob(f"*/{CONFIG}"))
        raise WorkbenchError(
            f"{path.as_posix()} isn't inside a git repository. Pass the repository's absolute path as `worktree`"
            + (f". Set up for Workbench below it: {', '.join(found)}" if found else "")
        )
    return Caller(store(), config.load(gitops.main_root(path)), gitops.toplevel(path), session)


def tool(function: Callable[..., str]) -> Callable[..., str]:
    """Register a tool. Rule violations become tool errors; if the database was stopped, start it and try once more."""

    @functools.wraps(function)
    def call(*args: Any, **options: Any) -> str:
        try:
            try:
                return function(*args, **options)
            except ServerSelectionTimeoutError:  # nothing was sent, so trying again is safe
                if not store().restart():
                    raise
                return function(*args, **options)
        except WorkbenchError as error:
            raise ToolError(str(error)) from None
        except ConnectionFailure as error:
            raise ToolError(
                f"lost the connection to the database ({type(error).__name__}). Check with task_open before "
                "repeating this call."
            ) from None

    return mcp.tool()(call)


class NewTask(BaseModel):  # noqa: D101 - a docstring would become part of the tool's schema
    title: str
    description: str = Field(description="Context and approach. Whoever works on it can't see this conversation")
    criteria: list[str] = Field(description="Acceptance criteria that can be checked by running something")
    depends_on: list[str] = Field(default=[], description="Existing tasks (T9) or the ref of others in this call")
    ref: str = Field(default="", description="A name other tasks in this call can depend on")
    priority: int = Field(default=2, ge=1, le=4, description="1 is the most urgent")
    gates: dict[Literal["approval", "review", "ship"], bool] | None = Field(
        default=None, description="Overrides the defaults"
    )
    model: str | None = None


class CriterionResult(BaseModel):  # noqa: D101 - a docstring would become part of the tool's schema
    id: str = Field(description="Like c1")
    evidence: str = Field(
        description="What shows it is met: a test, command output, path:line. With needs_owner, how to check it"
    )
    needs_owner: bool = Field(default=False, description="Only the user can check this one")


class Finding(BaseModel):  # noqa: D101 - a docstring would become part of the tool's schema
    severity: Literal["blocker", "major", "minor"]
    where: str = Field(default="", description="path:line; needed for blocker and major")
    text: str = Field(description="What is wrong, and what would fix it")


class JobUsage(BaseModel):  # noqa: D101 - a docstring would become part of the tool's schema
    job: str = Field(description="The job's code")
    tokens: int = Field(ge=0)


def dumps(items: list[BaseModel] | None) -> list[dict]:
    """Plain dicts, for the task rules."""
    return [i.model_dump() for i in items or []]


@tool
def task_add(
    tasks: list[NewTask],
    unattended: bool = False,
    feature: Annotated[str, Field(description="Short name, for tasks that land together on a feature branch")] = "",
    worktree: Worktree = "",
    session: Session = "",
) -> str:
    """Create tasks together, with dependencies between them. unattended: they are for unattended runs, so the
    ship gate applies by default. Turn on the review gate for risky ones. Interactive tasks have no gates by default.
    feature: each task lands on that feature's branch when it is finished, without the user, so the next can start. One more
    task is created that waits for all of them and brings the branch to the user as one pull request. The name of a
    feature that isn't shipped yet adds tasks to it."""
    who = caller(worktree, session)
    docs = rules.add(who.store, who.settings, dumps(tasks), unattended, feature)
    return "\n".join(
        "created "
        + views.line(d)
        + (f" on {d['feature']}" if d["feature"] else "")
        + (f" after {', '.join(f'T{x}' for x in d['depends_on'])}" if d["depends_on"] else "")
        for d in docs
    )


@tool
def task_claim(  # noqa: PLR0913, PLR0917
    task: Task = "",
    take_over: bool = False,
    run: Annotated[str, Field(description="An unattended run, like R3; instead of task")] = "",
    ended: Annotated[list[str] | None, Field(description="With run: job codes of agents that have ended")] = None,
    worktree: Worktree = "",
    session: Session = "",
) -> str:
    """Claim a task to work on it, and get its brief. take_over: take it from another session that the user says is
    finished; the user is asked to confirm. run: instead, claim a job for every free worker of that run. Start each entry
    of `dispatch` as a background agent. verdict: ok, wrap (start nothing new) or ended."""
    who = caller(worktree, session)
    if run:
        answer = rules.fill(who.store, who.settings, run, ended or [])
        if ended:
            started = [job["task"] for job in answer["dispatch"]]
            answer["cards"] = board.changed(who.store, rules.find(who.store, who.settings.project, run), ended, started)
        return json.dumps(answer, ensure_ascii=False)
    found = rules.claim(who.store, who.settings, rules.parse(task), who.holder, str(who.cwd), take_over)
    return views.brief(who.store, who.settings, found)


@tool
def task_open(
    task: Task,
    job: Annotated[str, Field(description="For agents of an unattended run: the code in your prompt")] = "",
    worktree: Worktree = "",
    session: Session = "",
    agent: Session = "",
) -> str:
    """The full brief for one task: criteria, description, plan, latest notes and relevant lessons. In a session it changes
    nothing in the checkout. For an agent with a job code it also prepares the agent's own worktree, once."""
    who = caller(worktree, session)
    if job or agent:
        number = rules.parse(task)
        found, said = rules.open_job(who.store, who.settings, number, job, rules.Agent(agent, who.cwd))
        if said and found["claim"]["kind"] == "work":
            said += (
                f"\ntask_update with checkpoint=true pushes to {found['branch']}; open the pull request from that branch into "
                f"{rules.base_of(who.settings, found)}."
            )
        return "\n\n".join(part for part in (said, views.brief(who.store, who.settings, found)) if part)
    found = rules.get(who.store, who.settings.project, rules.parse(task))
    if found["claim"] and found["claim"]["holder"] == who.holder:
        found = rules.touch(who.store, who.settings, found)
    return views.brief(who.store, who.settings, found)


@tool
def task_update(  # noqa: PLR0913, PLR0917
    task: Task,
    action: Literal["progress", "decision", "propose", "block", "release"],
    text: str,
    criteria: list[CriterionResult] | None = None,
    checkpoint: bool = False,
    worktree: Worktree = "",
    session: Session = "",
) -> str:
    """Record work on a task you hold. progress: what is done and what is next, so another session could continue.
    decision: a choice and why. propose: a plan for the user to approve. block: only the user can unblock it; say what is
    needed. release: stop working on it. criteria: evidence for those now met. checkpoint: also push the branch."""
    who = caller(worktree, session)
    out = rules.update(
        who.store, who.settings, rules.parse(task), who.holder, who.cwd, action, text, dumps(criteria), checkpoint
    )
    who.recorded()
    return out


@tool
def task_verify(task: Task, worktree: Worktree = "", session: Session = "") -> str:
    """Run the project's approved check commands on your committed work and record the result. task_finish needs it."""
    who = caller(worktree, session)
    return rules.verify(who.store, who.settings, rules.parse(task), who.holder, who.cwd)


@tool
def task_finish(  # noqa: PLR0913, PLR0917
    task: Task,
    summary: str,
    criteria: list[CriterionResult] | None = None,
    pr_url: str = "",
    lessons: list[str] | None = None,
    quirks: list[str] | None = None,
    no_lessons_reason: str = "",
    worktree: Worktree = "",
    session: Session = "",
) -> str:
    """Submit a task you hold. Needs a clean tree, passing task_verify on HEAD, evidence for every criterion, and lessons.
    A refusal lists everything missing. lessons: up to 5 short, reusable facts about this repo's code (gotchas, how
    something works). quirks: up to 3 about the tools, shell, OS or test harness. Neither: say why in no_lessons_reason."""
    who = caller(worktree, session)
    submission = rules.Submission(
        summary, dumps(criteria), pr_url.strip(), lessons or [], quirks or [], no_lessons_reason
    )
    out = rules.finish(who.store, who.settings, rules.parse(task), who.holder, who.cwd, submission)
    who.recorded()
    return out


@tool
def task_review(  # noqa: PLR0913, PLR0917
    task: Task,
    verdict: Literal["pass", "changes"],
    summary: str,
    findings: list[Finding] | None = None,
    worktree: Worktree = "",
    session: Session = "",
) -> str:
    """Submit your review of a task you hold for review. pass: it goes to the user, or lands on its feature branch; minor findings are fine. changes: it
    goes back to a worker, and needs at least one blocker or major finding with path:line."""
    who = caller(worktree, session)
    given = rules.Review(verdict, summary, dumps(findings))
    return rules.review(who.store, who.settings, rules.parse(task), who.holder, who.cwd, given)


@tool
def task_decide(
    task: Task,
    decision: Literal["approve", "reject", "shipped", "send_back", "unblock", "drop"],
    text: str = "",
    worktree: Worktree = "",
    session: Session = "",
) -> str:
    """Record the user's decision about a task; never decide for them. approve or reject a plan; shipped: its PR is merged;
    send_back: the PR needs changes; unblock; drop: it won't be done. reject and send_back need text."""
    who = caller(worktree, session)
    return rules.decide(who.store, who.settings, rules.parse(task), decision, text)


@tool
def task_link(  # noqa: PLR0913, PLR0917
    task: Task,
    vendor: Annotated[str, Field(description="github, jira, trac, linear or another system's name")] = "",
    key: Annotated[str, Field(description="As the system writes it: 42, or owner/name#42 elsewhere; ABC-12")] = "",
    url: str = "",
    remove: bool = False,
    worktree: Worktree = "",
    session: Session = "",
) -> str:
    """Link a task to its ticket in an issue tracker, replacing any earlier link. remove: unlink it. Only records the
    link: nothing is sent to the tracker."""
    who = caller(worktree, session)
    ticket = {"vendor": vendor.strip().lower(), "key": key.strip().lstrip("#"), "url": url.strip()}
    if not remove and not (ticket["vendor"] and ticket["key"]):
        raise WorkbenchError("vendor and key are needed")
    return rules.link(who.store, who.settings, rules.parse(task), None if remove else ticket)


def _start(who: Caller, workers: int, hours: float, replace: bool) -> dict:
    """Start a run, after closing one that was left open. The answer for the dispatcher."""
    rules.check_size(workers, hours)  # before an earlier run is ended for this one
    if why := rules.checks_problem(who.store, who.settings):
        raise WorkbenchError(why)
    earlier = rules.close_earlier(who.store, who.settings, replace)
    started = rules.begin(who.store, who.settings, who.session, workers, hours)
    answer = {**rules.status(who.store, started), "ends": time.strftime("%a %H:%M", time.localtime(started["ends"]))}
    if earlier:
        answer["earlier_run"] = summary.text(who.store, earlier)
    opened = os.environ.get("CLAUDE_PROJECT_DIR")
    if opened and not _belongs(Path(opened), who.settings.root):
        answer["warning"] = (
            f"this session was opened in {opened}, not in {who.settings.root.as_posix()}. Agents get their worktree from the "
            "session's folder, so they can't work on this repository from here. Open a session in it and start there."
        )
    return answer


def _belongs(folder: Path, root: Path) -> bool:
    """Whether the folder is in the repository with this main checkout."""
    try:
        return config.norm(gitops.main_root(folder)) == config.norm(root)
    except (WorkbenchError, OSError):
        return False


@tool
def run(  # noqa: PLR0913, PLR0917
    action: Literal["start", "status", "board", "usage", "wrap", "end"],
    workers: int = 0,
    hours: float = 0,
    replace: bool = False,
    run: Annotated[str, Field(description="Like R3; without it, the active run")] = "",
    usage: list[JobUsage] | None = None,
    worktree: Worktree = "",
    session: Session = "",
) -> str:
    """An unattended run, for /workbench:start. start: needs workers and hours; replace ends another active run, only if
    the user says so. status: what runs and what waits. board: every task as a card, to show on a page. usage: record the tokens of jobs that ended. wrap: start nothing
    new. end: hand back what is left and get the summary; works again for a run that has ended."""
    who = caller(worktree, session)
    if action == "start":
        return json.dumps(_start(who, workers, hours, replace), ensure_ascii=False)
    found = rules.find(who.store, who.settings.project, run)
    if action == "end":
        return summary.text(who.store, rules.end(who.store, who.settings, found))
    if action == "board":
        return json.dumps(board.cards(who.store, found), ensure_ascii=False)
    if action == "usage":
        rules.record_usage(who.store, found, {report.job: report.tokens for report in usage or []})
        return "recorded"
    if action == "wrap":
        rules.wrap(who.store, who.settings, found)
        found = rules.find(who.store, who.settings.project, found["name"])
    return json.dumps(rules.status(who.store, found), ensure_ascii=False)


@tool
def remember(  # noqa: PLR0913, PLR0917
    text: str = "",
    kind: Literal["code", "harness"] = "code",
    task: Task = "",
    remove: str = "",
    worktree: Worktree = "",
    session: Session = "",
) -> str:
    """Save one short, reusable lesson: about this repo's code, or (harness) about the tools, shell, OS or test harness.
    remove: instead, delete the lesson with this id."""
    who = caller(worktree, session)
    if remove:
        if not who.store.delete_memory(who.settings.project, remove):
            raise WorkbenchError(f"no lesson {remove} in {who.settings.project}")
        return f"removed lesson {remove}"
    options = memory.LessonOptions.from_settings(who.settings, kind, rules.parse(task) if task else None)
    done = memory.remember(who.store, who.settings.project, [text], options)
    if not done:
        raise WorkbenchError("that is too short to be a useful lesson")
    who.recorded()
    return f"{'merged with an existing lesson' if done[0]['merged'] else 'saved'} ({done[0]['id']})"


@tool
def search(query: str = "", limit: int = 5, worktree: Worktree = "", session: Session = "") -> str:
    """Search this project's lessons, task notes and tasks by meaning. Without a query: every open task, by status.
    Results are hints from earlier work; check them against the code."""
    who = caller(worktree, session)
    if not query.strip():
        return views.board(who.store, who.settings.project)
    count = max(1, min(limit, 20))
    lessons = memory.search(who.store, who.settings.project, query, limit=count, share=who.settings.memory["share"])
    notes = memory.search_notes(who.store, who.settings.project, query, limit=count)
    out = [
        f"- lesson {m['_id']} ({m.get('project')}, {memory.kind_of(m)}, match {s:.2f}): {m['text']}" for m, s in lessons
    ]
    out += [f"- T{n['task']} {views.note_line(n, 500)} (match {s:.2f})" for n, s in notes]
    return "\n".join(out) or "nothing stored matches that"


def main() -> None:
    """Serve MCP on stdin and stdout."""
    mcp.run()

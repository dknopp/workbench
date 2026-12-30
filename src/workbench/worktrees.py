"""Preparing the worktree that Claude Code made for a background agent. This is the only code that resets a checkout, so it
refuses unless the folder is provably that agent's own worktree and nothing in it could be lost."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

from workbench import gitops
from workbench.config import norm
from workbench.exceptions import WorkbenchError

FOLDER = Path(".claude") / "worktrees"  # below the main checkout; the folder's name is agent-<agent id>


def is_agents(cwd: Path, agent: str) -> bool:
    """Whether `cwd` is the top of the linked worktree that belongs to this agent. The guard hook supplies the id."""
    if not re.fullmatch(r"[A-Za-z0-9]+", agent or ""):
        return False
    git_dir, common = (
        norm(gitops.git(cwd, "rev-parse", "--path-format=absolute", flag)) for flag in ("--git-dir", "--git-common-dir")
    )
    # norm() follows links. The folder itself is compared by name, so that a link to another checkout never matches
    name = Path(norm(f"agent-{agent}")).name
    top, folder = Path(norm(gitops.toplevel(cwd))), norm(gitops.main_root(cwd) / FOLDER)
    in_place = norm(cwd) == str(top) and norm(top.parent) == folder and top.name == name
    return git_dir != common and in_place


def not_yours(cwd: Path) -> str:
    """The refusal for any folder that isn't the caller's own worktree."""
    return f"{Path(cwd).as_posix()} is not an agent's worktree of yours, so Workbench won't touch it"


def refusal(cwd: Path, agent: str, base: str) -> str | None:
    """Why this checkout must not be reset, or None."""
    if not is_agents(cwd, agent):
        return not_yours(cwd)
    own = gitops.branch(cwd)
    if own in (base, "main", "master"):
        return f"this worktree is on {own}, so Workbench won't reset it"
    if files := gitops.dirty(cwd):
        return f"this worktree has uncommitted files, so Workbench won't reset it: {gitops.describe_dirty(files)}"
    holders = gitops.git(cwd, "for-each-ref", "--contains", "HEAD", "--format=%(refname)").splitlines()
    if not [ref for ref in holders if ref != f"refs/heads/{own}"]:
        return "this worktree has commits that exist nowhere else, so Workbench won't reset it"
    return None


def for_worker(cwd: Path, agent: str, branch: str, base: str, also_merge: str = "") -> str:
    """Put a fresh worktree on the task's pushed work with the newest base merged in, or else on the base. Says which.
    `also_merge` is another branch whose work the task needs.

    The worktree stays on its own local branch; the task's branch only exists on the remote."""

    def work() -> str:
        others = [also_merge] if also_merge else []
        if not gitops.remote_head(cwd, branch):
            start = gitops.fetch(cwd, base)
            _reset(cwd, start)
            said = _merge(cwd, f"is at the newest origin/{base} ({start[:7]})", others)
            return f"{said} {branch} isn't on origin yet."
        start = gitops.fetch(cwd, branch)
        _reset(cwd, start)
        return _merge(cwd, f"has the earlier work from {branch} ({start[:7]})", [base, *others])

    return _once(cwd, agent, branch, base, work)


def _merge(cwd: Path, holds: str, names: list[str]) -> str:
    """Merge the newest of these remote branches in, one after the other, up to the first conflict. Says what the checkout
    has now."""
    for position, name in enumerate(names, 1):
        if files := gitops.merge(cwd, gitops.fetch(cwd, name)):
            left = "".join(
                f". Then merge origin/{other} in too: `git fetch origin {other}`, `git merge FETCH_HEAD`"
                for other in names[position:]
            )
            return (
                f"CONFLICTS: your checkout {holds}, and a merge of origin/{name} is in progress. "
                f"First resolve and commit: {', '.join(files)}{left}."
            )
    merged = " and ".join(f"origin/{name}" for name in names)
    return f"Your checkout {holds}" + (f", with the newest {merged} merged in." if merged else ".")


def for_reviewer(cwd: Path, agent: str, branch: str, base: str, also_merge: str = "") -> str:
    """Put a fresh worktree on exactly the head of the task's branch. `also_merge` is another branch that the worker merged in,
    whose changes aren't the task's."""

    def work() -> str:
        if not gitops.remote_head(cwd, branch):
            raise WorkbenchError(f"{branch} isn't on origin, so there is nothing to review")
        base_commit, start = gitops.fetch(cwd, base), gitops.fetch(cwd, branch)
        change = f"git diff {base_commit[:12]}...HEAD"
        if also_merge:
            change = (
                f"git log --cc HEAD --not {base_commit[:12]} {gitops.fetch(cwd, also_merge)[:12]} (a plain diff would also show what "
                f"came from origin/{also_merge}, which the task builds on)"
            )
        _reset(cwd, start)
        return f"Your checkout is at {start[:7]}, the head of {branch}. The change to review: {change}"

    return _once(cwd, agent, branch, base, work)


def opened(cwd: Path) -> bool:
    """Whether this worktree was ever prepared for a job."""
    return _marker(cwd).is_file()


def _marker(cwd: Path) -> Path:
    """In the worktree's own git folder, so it is never part of the work and goes when the worktree goes."""
    return Path(gitops.git(cwd, "rev-parse", "--path-format=absolute", "--git-dir")) / "workbench.json"


def _once(cwd: Path, agent: str, branch: str, base: str, work: Callable[[], str]) -> str:
    """Prepare the worktree and remember it. A repeat, because the first answer got lost, changes nothing. A failure puts
    the worktree back as it was, so that it can be tried again."""
    if not is_agents(cwd, agent):
        raise WorkbenchError(not_yours(cwd))
    marker, before = _marker(cwd), gitops.head(cwd)
    if marker.is_file():
        done = json.loads(marker.read_text(encoding="utf-8"))
        if (done["branch"], done["head"]) == (branch, before):
            return done["said"]
    if why := refusal(cwd, agent, base):
        raise WorkbenchError(why)
    try:
        said = work()
    except WorkbenchError:
        _reset(cwd, before)
        raise
    marker.write_text(json.dumps({"branch": branch, "head": gitops.head(cwd), "said": said}), encoding="utf-8")
    return said


def _reset(cwd: Path, commit: str) -> None:
    gitops.git(cwd, "reset", "--quiet", "--hard", commit)

"""Preparing the worktree that Claude Code made for a background agent. This is the only code that resets a checkout, so it
refuses unless the folder is provably that agent's own worktree and nothing in it could be lost."""

from __future__ import annotations

import re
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


def refusal(cwd: Path, agent: str, base: str) -> str | None:
    """Why this checkout must not be reset, or None."""
    if not is_agents(cwd, agent):
        return f"{Path(cwd).as_posix()} is not an agent's worktree of yours, so Workbench won't touch it"
    own = gitops.branch(cwd)
    if own in (base, "main", "master"):
        return f"this worktree is on {own}, so Workbench won't reset it"
    if files := gitops.dirty(cwd):
        return f"this worktree has uncommitted files, so Workbench won't reset it: {gitops.describe_dirty(files)}"
    holders = gitops.git(cwd, "for-each-ref", "--contains", "HEAD", "--format=%(refname)").splitlines()
    if not [ref for ref in holders if ref != f"refs/heads/{own}"]:
        return "this worktree has commits that exist nowhere else, so Workbench won't reset it"
    return None


def for_worker(cwd: Path, agent: str, branch: str, base: str) -> str:
    """Put a fresh worktree on the task's pushed work with the newest base merged in, or else on the base. Says which.

    The worktree stays on its own local branch; the task's branch only exists on the remote."""
    _refuse_unless_safe(cwd, agent, base)
    base_commit = gitops.fetch(cwd, base)
    if not gitops.remote_head(cwd, branch):
        gitops.git(cwd, "reset", "--quiet", "--hard", base_commit)
        return f"Your checkout is at the newest origin/{base} ({base_commit[:7]}). {branch} isn't on origin yet."
    start = gitops.fetch(cwd, branch)
    gitops.git(cwd, "reset", "--quiet", "--hard", start)
    if files := gitops.merge(cwd, base_commit):
        return (
            f"CONFLICTS: your checkout has the earlier work from {branch} ({start[:7]}), and a merge of origin/{base} is "
            f"in progress. First resolve and commit: {', '.join(files)}"
        )
    return f"Your checkout has the earlier work from {branch} ({start[:7]}), with the newest origin/{base} merged in."


def for_reviewer(cwd: Path, agent: str, branch: str, base: str) -> str:
    """Put a fresh worktree on exactly the head of the task's branch."""
    _refuse_unless_safe(cwd, agent, base)
    if not gitops.remote_head(cwd, branch):
        raise WorkbenchError(f"{branch} isn't on origin, so there is nothing to review")
    start = gitops.fetch(cwd, branch)
    gitops.git(cwd, "reset", "--quiet", "--hard", start)
    return f"Your checkout is at {start[:7]}, the head of {branch}. It is to be merged into origin/{base}."


def _refuse_unless_safe(cwd: Path, agent: str, base: str) -> None:
    if why := refusal(cwd, agent, base):
        raise WorkbenchError(why)

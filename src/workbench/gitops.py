"""Git and running the project's checks. Every call takes its directory explicitly; nothing changes the process's own."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import time
from pathlib import Path

from workbench.exceptions import WorkbenchError

FILES_SHOWN = 8


def run(cwd: Path | str, *args: str) -> subprocess.CompletedProcess:
    """Run git and return the result, whether or not it worked."""
    return subprocess.run(
        ["git", *args],
        check=False,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )


def git(cwd: Path | str, *args: str) -> str:
    """Run git and return its output; a failure is an error."""
    result = run(cwd, *args)
    if result.returncode != 0:
        raise WorkbenchError(
            f"`git {' '.join(args[:3])}` failed ({result.returncode}): {(result.stderr or result.stdout).strip()[-800:]}"
        )
    return result.stdout.strip()


def toplevel(cwd: Path | str) -> Path:
    """The top folder of the checkout."""
    result = run(cwd, "rev-parse", "--show-toplevel")
    if result.returncode != 0:
        raise WorkbenchError(f"{Path(cwd).as_posix()} is not inside a git repository")
    return Path(result.stdout.strip())


def main_root(cwd: Path | str) -> Path:
    """The main checkout, also from a linked worktree. Config is read here, so a worker can't weaken its own checks."""
    common = Path(git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    return common.parent if common.name == ".git" else toplevel(cwd)


def head(cwd: Path) -> str:
    """The commit that HEAD points to, or "" before the first one."""
    result = run(cwd, "rev-parse", "--verify", "HEAD")
    return result.stdout.strip() if result.returncode == 0 else ""


def branch(cwd: Path) -> str:
    """The current branch, or "" when HEAD is detached."""
    return run(cwd, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()


def dirty(cwd: Path) -> list[str]:
    """The `git status` line of every uncommitted file."""
    return [line for line in git(cwd, "status", "--porcelain").splitlines() if line.strip()]


def describe_dirty(files: list[str]) -> str:
    """Those lines in one, cut after the first few."""
    return ", ".join(f.strip() for f in files[:FILES_SHOWN]) + (
        f" and {len(files) - FILES_SHOWN} more" if len(files) > FILES_SHOWN else ""
    )


def push(cwd: Path, name: str, base: str) -> None:
    """Push HEAD to a task branch, never to the base branch."""
    if name in (base, "main", "master"):
        raise WorkbenchError(f"Workbench never pushes to {name}. Work on a task branch.")
    git(cwd, "push", "--quiet", "origin", f"HEAD:refs/heads/{name}")


def remote_head(cwd: Path, name: str) -> str:
    """The commit of a branch on the remote, or ""."""
    out = git(cwd, "ls-remote", "origin", f"refs/heads/{name}")
    return out.split()[0] if out else ""


def fetch(cwd: Path, name: str) -> str:
    """Fetch one branch from the remote and return its commit. Leaves the shared origin/* refs alone, because parallel
    workers would fail on each other's locks."""
    git(cwd, "fetch", "--quiet", "--no-auto-maintenance", "--refmap=", "origin", f"refs/heads/{name}")
    return git(cwd, "rev-parse", "FETCH_HEAD")


def merge(cwd: Path, commit: str) -> list[str]:
    """Merge a commit into HEAD. Returns the files in conflict and leaves those to resolve; any other failure is an
    error. Commit hooks are skipped: task_verify runs the checks."""
    result = run(cwd, "merge", "--quiet", "--no-edit", "--no-verify", commit)
    files = git(cwd, "diff", "--name-only", "--diff-filter=U").splitlines()
    if result.returncode != 0 and not files:
        raise WorkbenchError(f"git merge failed: {(result.stderr or result.stdout).strip()[-300:]}")
    return files


def conflicts(cwd: Path, base: str) -> bool:
    """Whether HEAD conflicts with the base branch on the remote. An unexpected git failure is an error, not a "no"."""
    result = run(cwd, "merge-tree", "--write-tree", fetch(cwd, base), "HEAD")
    if result.returncode not in (0, 1):
        raise WorkbenchError(
            f"git merge-tree failed ({result.returncode}): {(result.stderr or result.stdout).strip()[-300:]}"
        )
    return result.returncode == 1


def _kill(process: subprocess.Popen) -> None:
    """Kill a check command and what it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, check=False)
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)


def run_check(cwd: Path, command: str, timeout_s: float) -> dict:
    """Run one check command and return its exit code, duration and the end of its output."""
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_RUN_RECURSION_DEPTH")}
    started = time.time()
    process = subprocess.Popen(
        command,
        shell=True,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=os.name != "nt",
    )
    try:
        out, code = process.communicate(timeout=timeout_s)[0], process.returncode
    except subprocess.TimeoutExpired:
        _kill(process)
        out, code = process.communicate()[0] + f"\n(stopped after {timeout_s / 60:g} minutes)".encode(), -1
    return {
        "command": command,
        "exit": code,
        "seconds": round(time.time() - started, 1),
        "tail": out.decode("utf-8", "replace").replace("\r\n", "\n")[-2000:],
    }

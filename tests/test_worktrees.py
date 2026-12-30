"""Preparing an agent's worktree. Above all: nothing that could be the user's own checkout or work is ever reset."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from conftest import commit, git

from workbench import worktrees
from workbench.exceptions import WorkbenchError

AGENT = "a058c0a64b19498d6"
BRANCH = "wb/T1"


def agent_worktree(repo: Path, agent: str = AGENT, start: str = "main") -> Path:
    """A worktree as Claude Code makes them for `isolation: worktree`."""
    path = repo / ".claude" / "worktrees" / f"agent-{agent}"
    git(repo, "worktree", "add", "-q", "-b", f"worktree-agent-{agent}", str(path), start)
    return path


def push_from_elsewhere(repo: Path, branch: str, content: str, name: str = "a.txt") -> str:
    """Another clone pushes a commit to a branch; the user's clone doesn't know yet."""
    other = repo.parent / f"other-{branch.replace('/', '-')}"
    git(repo.parent, "clone", "-q", str(repo.parent / "remote.git"), str(other))
    if branch != "main":
        git(other, "checkout", "-qb", branch)
    (other / name).write_text(content)
    sha = commit(other, f"work on {branch}")
    git(other, "push", "-q", "origin", f"HEAD:{branch}")
    return sha


def state(path: Path) -> tuple:
    """Everything a reset would change."""
    files = {p.name: p.read_bytes() for p in path.iterdir() if p.is_file() and p.name != ".git"}
    return git(path, "rev-parse", "HEAD"), git(path, "status", "--porcelain", "--untracked-files=no"), files


def refused(path: Path, why: str, agent: str = AGENT) -> None:
    before = state(path)
    for prepare in (worktrees.for_worker, worktrees.for_reviewer):
        with pytest.raises(WorkbenchError, match=why):
            prepare(path, agent, BRANCH, "main")
        assert state(path) == before


# ------------------------------------------------------------------ what must never be reset


@pytest.fixture
def ahead(repo):
    """The remote is ahead, so that a wrong reset would be visible."""
    push_from_elsewhere(repo, "main", "newer\n")
    return repo


def test_the_users_checkout_is_never_reset(ahead):
    refused(ahead, "not an agent's worktree")
    refused(ahead, "not an agent's worktree", agent=ahead.name)


def test_the_users_checkout_is_refused_even_when_it_is_named_like_an_agents(ahead, tmp_path):
    clone = tmp_path / ".claude" / "worktrees" / f"agent-{AGENT}"
    git(tmp_path, "clone", "-q", str(tmp_path / "remote.git"), str(clone))
    refused(clone, "not an agent's worktree")


def test_a_clone_inside_the_worktrees_folder_is_refused(ahead, tmp_path):
    clone = ahead / ".claude" / "worktrees" / f"agent-{AGENT}"
    git(tmp_path, "clone", "-q", str(tmp_path / "remote.git"), str(clone))
    refused(clone, "not an agent's worktree")


def test_the_users_own_worktrees_are_refused(ahead, tmp_path):
    outside, inside = tmp_path / f"agent-{AGENT}", ahead / ".claude" / "worktrees" / "my-feature"
    git(ahead, "worktree", "add", "-q", "-b", "one", str(outside))
    git(ahead, "worktree", "add", "-q", "-b", "two", str(inside))
    refused(outside, "not an agent's worktree")
    refused(inside, "not an agent's worktree")


def test_another_agents_worktree_is_refused(ahead):
    path = agent_worktree(ahead)
    refused(path, "not an agent's worktree", agent="b999")


@pytest.mark.parametrize("agent", ["", "../x", "."])
def test_an_unknown_agent_is_refused(ahead, agent):
    refused(agent_worktree(ahead), "not an agent's worktree", agent=agent)


@pytest.mark.parametrize("target", ["main checkout", "the user's linked worktree"])
def test_a_link_to_the_users_checkout_is_refused(ahead, tmp_path, target):
    real = ahead
    if target != "main checkout":
        real = tmp_path / "mine"
        git(ahead, "worktree", "add", "-q", "-b", "mine", str(real))
    link = ahead / ".claude" / "worktrees" / f"agent-{AGENT}"
    link.parent.mkdir(parents=True)
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True)
    else:
        link.symlink_to(real, target_is_directory=True)
    refused(link, "not an agent's worktree")


def test_a_subfolder_of_the_worktree_is_refused(ahead):
    path = agent_worktree(ahead)
    (path / "sub").mkdir()
    with pytest.raises(WorkbenchError, match="not an agent's worktree"):
        worktrees.for_worker(path / "sub", AGENT, BRANCH, "main")


def test_uncommitted_work_is_never_thrown_away(ahead):
    path = agent_worktree(ahead)
    (path / "new.txt").write_text("untracked")
    refused(path, "uncommitted")
    (path / "new.txt").unlink()
    (path / "a.txt").write_text("changed\n")
    refused(path, "uncommitted")


def test_commits_that_exist_nowhere_else_are_never_thrown_away(ahead):
    path = agent_worktree(ahead)
    (path / "a.txt").write_text("precious\n")
    commit(path)
    refused(path, "exist nowhere else")


def test_a_worktree_on_the_base_branch_is_refused(ahead):
    git(ahead, "checkout", "-qb", "mine")
    path = ahead / ".claude" / "worktrees" / f"agent-{AGENT}"
    git(ahead, "worktree", "add", "-q", str(path), "main")
    refused(path, "is on main")


# ------------------------------------------------------------------ what it does otherwise


def test_new_work_starts_from_the_remote_base(repo):
    path, mine = agent_worktree(repo), git(repo, "rev-parse", "HEAD")
    newest = push_from_elsewhere(repo, "main", "newer\n")
    said = worktrees.for_worker(path, AGENT, BRANCH, "main")
    assert git(path, "rev-parse", "HEAD") == newest and "origin/main" in said
    assert git(path, "symbolic-ref", "--short", "HEAD") == f"worktree-agent-{AGENT}"
    assert git(repo, "rev-parse", "HEAD") == mine and (repo / "a.txt").read_text() == "one\n"


def test_work_continues_from_the_last_checkpoint_with_the_base_merged_in(repo):
    path = agent_worktree(repo)
    checkpoint = push_from_elsewhere(repo, BRANCH, "half\n", "b.txt")
    newest = push_from_elsewhere(repo, "main", "newer\n")
    said = worktrees.for_worker(path, AGENT, BRANCH, "main")
    assert (path / "b.txt").read_text() == "half\n" and (path / "a.txt").read_text() == "newer\n"
    assert git(path, "status", "--porcelain") == "" and "CONFLICTS" not in said
    for sha in (checkpoint, newest):
        git(path, "merge-base", "--is-ancestor", sha, "HEAD")


def test_conflicts_with_the_base_are_reported_and_left_to_resolve(repo):
    path = agent_worktree(repo)
    push_from_elsewhere(repo, BRANCH, "mine\n")
    push_from_elsewhere(repo, "main", "theirs\n")
    said = worktrees.for_worker(path, AGENT, BRANCH, "main")
    assert said.startswith("CONFLICTS") and "a.txt" in said
    assert "<<<<<<<" in (path / "a.txt").read_text()


@pytest.mark.parametrize("clash", ["feature", "main"])
def test_a_conflict_names_what_is_still_to_merge(repo, clash):
    path = agent_worktree(repo)
    push_from_elsewhere(repo, BRANCH, "mine\n")
    push_from_elsewhere(repo, "feature", "theirs\n", "a.txt" if clash == "feature" else "b.txt")
    push_from_elsewhere(repo, "main", "theirs\n", "a.txt" if clash == "main" else "c.txt")
    said = worktrees.for_worker(path, AGENT, BRANCH, "feature", "main")
    assert f"a merge of origin/{clash} is in progress" in said and "a.txt" in said
    assert ("Then merge origin/main in too" in said) is (clash == "feature")
    assert (path / "b.txt").exists() is (clash == "main")


def test_a_reviewer_gets_exactly_the_branch_head(repo):
    path = agent_worktree(repo)
    head = push_from_elsewhere(repo, BRANCH, "mine\n")
    push_from_elsewhere(repo, "main", "theirs\n")
    worktrees.for_reviewer(path, AGENT, BRANCH, "main")
    assert git(path, "rev-parse", "HEAD") == head


def test_there_is_nothing_to_review_without_the_branch(repo):
    with pytest.raises(WorkbenchError, match="isn't on origin"):
        worktrees.for_reviewer(agent_worktree(repo), AGENT, BRANCH, "main")


@pytest.mark.parametrize("theirs", ["newer\n", "clash\n"])
def test_preparing_again_changes_nothing(repo, theirs):
    """The answer to the first call can get lost, for example when the database goes away."""
    path = agent_worktree(repo)
    push_from_elsewhere(repo, BRANCH, "mine\n", "b.txt" if theirs == "newer\n" else "a.txt")
    push_from_elsewhere(repo, "main", theirs)
    said = worktrees.for_worker(path, AGENT, BRANCH, "main")
    before = state(path)
    assert worktrees.for_worker(path, AGENT, BRANCH, "main") == said and state(path) == before
    if theirs == "newer\n":  # but the agent's own commits are never reset
        (path / "c.txt").write_text("precious")
        commit(path)
        refused(path, "exist nowhere else")


def test_a_failure_puts_the_worktree_back(repo, monkeypatch):
    def fail(cwd, commit):
        raise WorkbenchError("git merge failed")

    path = agent_worktree(repo)
    push_from_elsewhere(repo, BRANCH, "mine\n")
    before = state(path)
    with monkeypatch.context() as patch:
        patch.setattr(worktrees.gitops, "merge", fail)
        with pytest.raises(WorkbenchError, match="merge failed"):
            worktrees.for_worker(path, AGENT, BRANCH, "main")
    assert state(path) == before and not worktrees.opened(path)
    assert "earlier work" in worktrees.for_worker(path, AGENT, BRANCH, "main")

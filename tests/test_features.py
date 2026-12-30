"""Feature branches: tasks land on one as they finish, and its last task brings it to the user."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import guard
import pytest
from conftest import commit, git
from test_runs import MAJOR, RISKY, fill, give_review, open_as, started
from test_tasks import P, add, approve_checks, done, finish, spec

from workbench import board, gitops, summary, tasks, views
from workbench.exceptions import WorkbenchError
from workbench.tasks import features

BRANCH = "wb/feature/live-timing"


@pytest.fixture
def run(store, settings):
    approve_checks(store, settings)
    return tasks.begin(store, settings, "S1", 3, 1)["name"]


def plan(store, settings, *specs, feature="Live timing"):
    return [doc["number"] for doc in tasks.add(store, settings, list(specs), True, feature)]


def write(path, name, text="x\n"):
    (path / name).write_text(text)
    return commit(path)


def submit(store, settings, number, path, who, **more):  # noqa: PLR0913, PLR0917
    tasks.update(store, settings, number, who, path, "progress", "did it", [], True)
    tasks.verify(store, settings, number, who, path)
    return finish(store, settings, number, path, who, pr_url=f"https://x/{number}", **more)


def remote(repo, branch=BRANCH) -> str:
    return gitops.remote_head(repo, branch)


def on_remote(repo, branch=BRANCH) -> set[str]:
    return set(git(repo, "ls-tree", "--name-only", gitops.fetch(repo, branch)).split())


def status(store, number) -> str:
    return tasks.get(store, P, number)["status"]


# ------------------------------------------------------------------ planning


def test_a_feature_gets_a_task_that_ships_it(store, settings):
    numbers = plan(store, settings, spec("a", ref="a"), spec("b", depends_on=["a"], gates=RISKY))
    first, second, last = (tasks.get(store, P, number) for number in numbers)
    assert (first["feature"], first["branch"], first["gates"]["ship"]) == (BRANCH, "wb/T1", False)
    assert second["gates"] == {"approval": False, "review": True, "ship": False}
    assert (last["ships"], last["branch"], last["feature"]) == (BRANCH, BRANCH, None)
    assert last["title"] == "Ship Live timing" and last["depends_on"] == [1, 2] and last["gates"]["ship"]


def test_tasks_can_join_a_feature_until_it_ships(store, settings):
    plan(store, settings, spec("a"))
    assert plan(store, settings, spec("late", depends_on=["T1"])) == [3]
    assert tasks.get(store, P, 2)["depends_on"] == [1, 3]
    store.collection("tasks").update_one({"number": 2}, {"$set": {"status": "ship"}})
    with pytest.raises(WorkbenchError, match="T2, which ships .* is already ship"):
        plan(store, settings, spec("too late"))
    assert store.collection("tasks").count_documents({"title": "too late"}) == 0


def test_dependencies_must_be_on_the_branch_a_task_starts_from(store, settings):
    add(store, settings, spec("on its own"), unattended=True)
    with pytest.raises(WorkbenchError, match="T1 isn't part of"):
        plan(store, settings, spec("a", depends_on=["T1"]))
    plan(store, settings, spec("a"))
    with pytest.raises(WorkbenchError, match="T2 only lands on .* Depend on T3"):
        add(store, settings, spec("outside", depends_on=["T2"]))
    add(store, settings, spec("outside", depends_on=["T3"]))
    store.collection("tasks").update_many({}, {"$set": {"status": "done"}})
    plan(store, settings, spec("next", depends_on=["T1", "T2"]), feature="another")


@pytest.mark.parametrize("name, gates, why", [("!!", None, "needs letters"), ("x", {"ship": True}, "has no ship gate")])
def test_a_feature_that_makes_no_sense_creates_nothing(store, settings, name, gates, why):  # noqa: PLR0913, PLR0917
    with pytest.raises(WorkbenchError, match=why):
        plan(store, settings, spec("a", gates=gates), feature=name)
    assert store.collection("tasks").count_documents({}) == 0


def test_a_dropped_task_does_not_hold_up_its_feature(store, settings):
    plan(store, settings, spec("a"), spec("b"))
    tasks.decide(store, settings, 2, "drop", "")
    assert tasks.get(store, P, 3)["depends_on"] == [1]


def test_a_feature_with_nothing_left_is_not_shipped(store, settings, run):
    plan(store, settings, spec("a"), spec("b"))
    assert tasks.decide(store, settings, 1, "drop", "") == "T1 is dropped"
    assert status(store, 3) == "todo"
    assert "so is T3, because nothing is left to ship" in tasks.decide(store, settings, 2, "drop", "")
    assert status(store, 3) == "dropped" and started(fill(store, settings, run)) == []
    with pytest.raises(WorkbenchError, match="already dropped. Use another feature name$"):
        plan(store, settings, spec("again"))


def test_a_task_that_joins_while_the_last_one_is_dropped_still_ships(store, settings, monkeypatch):
    plan(store, settings, spec("a"))
    move = features.move

    def join_first(*args, **options):
        plan(store, settings, spec("just in time"))
        return move(*args, **options)

    monkeypatch.setattr(features, "move", join_first)
    assert tasks.decide(store, settings, 1, "drop", "") == "T1 is dropped"
    assert status(store, 2) == "todo" and tasks.get(store, P, 2)["depends_on"] == [3]


def test_what_landed_is_shipped_when_the_rest_is_dropped(store, settings, run):
    plan(store, settings, spec("a"), spec("b"))
    store.collection("tasks").update_one({"number": 1}, {"$set": {"status": "done"}})
    tasks.decide(store, settings, 2, "drop", "")
    assert status(store, 3) == "todo" and started(fill(store, settings, run)) == ["T3"]


def test_dropping_the_task_that_ships_leaves_the_others(store, settings):
    plan(store, settings, spec("a"))
    assert tasks.decide(store, settings, 2, "drop", "") == "T2 is dropped"
    assert tasks.decide(store, settings, 1, "drop", "") == "T1 is dropped"


# ------------------------------------------------------------------ work from outside the feature


@pytest.fixture
def late(store, settings, repo, run):
    """A feature's branch that is older than work on main which T4, a risky task of that feature, needs. T2 needs nothing."""
    add(store, settings, spec("outside"), unattended=True)
    plan(store, settings, spec("a"))
    gitops.ensure_branch(repo, BRANCH, "main")
    write(repo, "outside.txt")
    git(repo, "push", "-q", "origin", "HEAD:main")
    store.collection("tasks").update_one({"number": 1}, {"$set": {"status": "done"}})
    plan(store, settings, spec("needs it", depends_on=["T1"], gates=RISKY))
    return {job["task"]: job for job in fill(store, settings, run)["dispatch"]}


def test_a_task_starts_with_the_outside_work_it_needs(store, settings, repo, late):
    path, _, said = open_as(store, settings, repo, late["T4"], "a1")
    assert (path / "outside.txt").exists() and "with the newest origin/main merged in" in said
    assert "with the newest main merged in, for T1" in said
    path, _, said = open_as(store, settings, repo, late["T2"], "a2")
    assert not (path / "outside.txt").exists() and "merged in" not in said


def test_the_reviewer_sees_only_the_tasks_own_change(store, settings, repo, run, late):
    path, who, _ = open_as(store, settings, repo, late["T4"], "a1")
    write(path, "own.txt")
    submit(store, settings, 4, path, who)
    other, other_who, _ = open_as(store, settings, repo, late["T2"], "a2")
    write(other, "other.txt")
    submit(store, settings, 2, other, other_who)
    (review,) = fill(store, settings, run)["dispatch"]
    path, who, said = open_as(store, settings, repo, review, "b1")
    command = said.partition("The change to review: git ")[2].partition(" (")[0]
    shown = git(path, *command.split())
    assert "own.txt" in shown and "outside.txt" not in shown

    # Main moves on, but work that passed gets only the feature merged in, so it needs no second review
    assert "it is now todo" in give_review(store, settings, 4, path, who)
    write(repo, "later.txt")
    git(repo, "push", "-q", "origin", "HEAD:main")
    (job,) = fill(store, settings, run)["dispatch"]
    path, who, _ = open_as(store, settings, repo, job, "a3")
    assert (path / "other.txt").exists() and not (path / "later.txt").exists()
    submit(store, settings, 4, path, who)
    assert status(store, 4) == "done" and {"own.txt", "other.txt", "outside.txt"} <= on_remote(repo)


# ------------------------------------------------------------------ landing


def test_a_chain_runs_to_one_pull_request_without_the_user(store, settings, repo, run):
    main = remote(repo, "main")
    plan(store, settings, spec("a", ref="a"), spec("b", depends_on=["a"]))
    (job,) = fill(store, settings, run)["dispatch"]
    path, who, _ = open_as(store, settings, repo, job, "a1")
    write(path, "one.txt")
    said = submit(store, settings, 1, path, who, criteria=[done(needs_owner=True, evidence="look at it")])
    assert f"landed on {BRANCH}" in said and "now ready: T2" in said

    (job,) = fill(store, settings, run)["dispatch"]
    path, who, said = open_as(store, settings, repo, job, "a2")
    assert job["task"] == "T2" and (path / "one.txt").exists() and f"origin/{BRANCH}" in said
    write(path, "two.txt")
    submit(store, settings, 2, path, who)

    push_main = write(repo, "hotfix.txt")
    git(repo, "push", "-q", "origin", "HEAD:main")
    (job,) = fill(store, settings, run)["dispatch"]
    path, who, said = open_as(store, settings, repo, job, "a3")
    assert job["task"] == "T3" and "for the user to check: it works (look at it)" in said and "https://x/2" in said
    assert {"one.txt", "two.txt", "hotfix.txt"} <= {file.name for file in path.iterdir()}
    two = [done("c1"), done("c2")]
    assert "ready for the user to ship" in submit(store, settings, 3, path, who, criteria=two)
    assert {"one.txt", "two.txt", "hotfix.txt"} <= on_remote(repo)
    assert remote(repo, "main") == push_main != main  # only the user's own push

    out = summary.text(store, tasks.find(store, P))
    assert "merge https://x/3 (with T1, T2)" in out and "T1: check yourself: it works (look at it)" in out
    cards = {card["key"]: card["tag"] for card in board.cards(store, tasks.find(store, P))}
    assert cards == {"T1": "On the feature branch", "T2": "On the feature branch", "T3": "Ready to merge"}


@pytest.mark.parametrize("same_file", [False, True])
def test_of_two_parallel_tasks_the_second_merges_first(store, settings, repo, run, same_file):  # noqa: PLR0913, PLR0917
    plan(store, settings, spec("a"), spec("b"))
    one, two = fill(store, settings, run)["dispatch"]
    first, second = open_as(store, settings, repo, one, "a1"), open_as(store, settings, repo, two, "a2")
    write(first[0], "same.txt" if same_file else "one.txt", "first\n")
    write(second[0], "same.txt" if same_file else "two.txt", "second\n")
    submit(store, settings, 1, *first[:2])
    before = remote(repo)
    with pytest.raises(WorkbenchError, match="other work landed on"):
        submit(store, settings, 2, *second[:2])
    assert remote(repo) == before and status(store, 2) == "doing"
    path, who, _ = second
    assert bool(gitops.merge(path, gitops.fetch(path, BRANCH))) is same_file
    if same_file:
        write(path, "same.txt", "both\n")
    with pytest.raises(WorkbenchError, match="call task_verify again"):  # the merge itself was never checked
        finish(store, settings, 2, path, who, pr_url="https://x/2")
    submit(store, settings, 2, path, who)
    assert remote(repo) == git(path, "rev-parse", "HEAD") == tasks.get(store, P, 2)["checks"]["commit"]


def test_work_that_lands_after_the_check_refuses_the_task(store, settings, repo, run, monkeypatch):
    plan(store, settings, spec("a"), spec("b"))
    one, two = fill(store, settings, run)["dispatch"]
    first, second = open_as(store, settings, repo, one, "a1"), open_as(store, settings, repo, two, "a2")
    write(first[0], "one.txt")
    write(second[0], "two.txt")
    submit(store, settings, 1, *first[:2])
    monkeypatch.setattr(gitops, "can_land", lambda *_: True)  # it looked fine a moment earlier
    with pytest.raises(WorkbenchError, match="other work landed on"):
        submit(store, settings, 2, *second[:2])
    assert status(store, 2) == "doing" and on_remote(repo) >= {"one.txt"} and "two.txt" not in on_remote(repo)


def test_landing_twice_is_fine_even_if_others_landed_since(store, settings, repo, run):
    plan(store, settings, spec("a"))
    (job,) = fill(store, settings, run)["dispatch"]
    path, who, _ = open_as(store, settings, repo, job, "a1")
    write(path, "one.txt")
    submit(store, settings, 1, path, who)
    git(repo, "checkout", "-q", remote(repo))
    write(repo, "later.txt")
    assert gitops.land(repo, BRANCH)
    assert gitops.land(path, BRANCH) and gitops.can_land(path, BRANCH) and "later.txt" in on_remote(repo)


def test_a_push_that_fails_for_another_reason_is_an_error(repo, tmp_path):
    gitops.ensure_branch(repo, BRANCH, "main")
    hook = tmp_path / "remote.git" / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho not today\nexit 1\n", newline="\n")
    hook.chmod(0o755)
    write(repo, "one.txt")
    with pytest.raises(WorkbenchError, match="couldn't push to"):
        gitops.land(repo, BRANCH)


def test_the_branch_is_made_once_by_many(repo):
    with ThreadPoolExecutor(4) as pool:
        clones = [repo.parent / f"c{i}" for i in range(4)]
        list(pool.map(lambda path: git(repo.parent, "clone", "-q", str(repo.parent / "remote.git"), str(path)), clones))
        list(pool.map(lambda path: gitops.ensure_branch(path, BRANCH, "main"), clones))
    assert remote(repo) == remote(repo, "main")


# ------------------------------------------------------------------ reviews


@pytest.fixture
def reviewed(store, settings, repo, run):
    """A risky task under review while another task has landed: the reviewer's checkout and name."""
    plan(store, settings, spec("risky", gates=RISKY), spec("other"))
    risky, other = fill(store, settings, run)["dispatch"]
    first, second = open_as(store, settings, repo, risky, "a1"), open_as(store, settings, repo, other, "a2")
    write(first[0], "risky.txt")
    assert "waiting for review" in submit(store, settings, 1, *first[:2])
    assert "risky.txt" not in on_remote(repo)
    (review,) = fill(store, settings, run)["dispatch"]
    reviewer = open_as(store, settings, repo, review, "b1")[:2]
    return reviewer, second[:2]


def test_reviewed_work_lands_when_it_passes(store, settings, repo, reviewed):
    assert "it is now done" in give_review(store, settings, 1, *reviewed[0])
    assert "risky.txt" in on_remote(repo)


def test_work_that_fails_review_does_not_land(store, settings, repo, reviewed):
    give_review(store, settings, 1, *reviewed[0], "changes", [MAJOR])
    assert status(store, 1) == "todo" and "risky.txt" not in on_remote(repo)


@pytest.mark.parametrize("extra, expected", [(False, "done"), (True, "review")])
def test_only_a_plain_merge_skips_the_second_review(store, settings, repo, run, reviewed, extra, expected):  # noqa: PLR0913, PLR0917
    reviewer, other = reviewed
    write(other[0], "other.txt")
    submit(store, settings, 2, *other)
    said = give_review(store, settings, 1, *reviewer)
    assert "it is now todo, because other work landed" in said and "risky.txt" not in on_remote(repo)
    (job,) = fill(store, settings, run)["dispatch"]
    path, who, said = open_as(store, settings, repo, job, "a3")
    assert "Only the landing is left" in said and {"risky.txt", "other.txt"} <= {f.name for f in path.iterdir()}
    if extra:
        write(path, "sneaky.txt")
    submit(store, settings, 1, path, who)
    assert status(store, 1) == expected and ("risky.txt" in on_remote(repo)) is (expected == "done")


# ------------------------------------------------------------------ what stays closed


def test_a_session_can_not_push_to_the_feature_by_a_checkpoint(store, settings, repo):
    approve_checks(store, settings)
    plan(store, settings, spec("a"))
    tasks.claim(store, settings, 1, "A", str(repo))
    assert remote(repo) and f"lands on {BRANCH}" in views.brief(store, settings, tasks.get(store, P, 1))
    git(repo, "checkout", "-qb", BRANCH)
    write(repo, "one.txt")
    with pytest.raises(WorkbenchError, match="never pushes to wb/feature"):
        tasks.update(store, settings, 1, "A", repo, "progress", "x", [], True)
    git(repo, "checkout", "-qb", "mine")
    submit(store, settings, 1, repo, "A")
    assert "one.txt" in on_remote(repo)


def test_the_guard_keeps_agents_off_feature_branches(repo):
    def decided(command, kind="workbench:worker"):
        call = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo), "agent_type": kind}
        return (guard.decide({**call, "agent_id": "a1"}) or {}).get("permissionDecision")

    assert decided(f"git push origin HEAD:{BRANCH}") == "deny"
    assert decided(f"git push origin HEAD:refs/heads/{BRANCH}", "workbench:reviewer") == "deny"
    assert decided("git push origin HEAD:wb/T1") is None
    assert decided("gh pr merge 4") == "deny"


def test_tasks_from_before_features_still_work(store, settings, repo, run):
    add(store, settings, unattended=True)
    store.collection("tasks").update_one({}, {"$unset": {"feature": "", "ships": ""}})
    answer = fill(store, settings, run)
    assert started(answer) == ["T1"]
    path, who, _ = open_as(store, settings, repo, answer["dispatch"][0], "a1")
    write(path, "one.txt")
    assert "ready for the user to ship" in submit(store, settings, 1, path, who)

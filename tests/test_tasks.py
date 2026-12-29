from __future__ import annotations

import itertools
import multiprocessing
import time

import pytest
from conftest import URI, commit, git

from workbench import config, tasks, views
from workbench.exceptions import WorkbenchError
from workbench.store import Store

P = "me/demo"


def spec(title="Reject expired tokens", **overrides):
    return {
        "title": title,
        "description": "",
        "criteria": ["it works"],
        "depends_on": [],
        "ref": "",
        "priority": 2,
        "gates": None,
        "model": None,
        **overrides,
    }


def add(store, settings, *specs, unattended=False):
    return [d["number"] for d in tasks.add(store, settings, list(specs) or [spec()], unattended)]


def approve_checks(store, settings):
    store.set_project(P, checks={"hash": settings.checks_hash})


def done(number="c1", **overrides):
    return {"id": number, "evidence": "tests/test_x.py passes", "needs_owner": False, **overrides}


def finish(store, settings, number, cwd, who="A", **overrides):
    arguments = {
        "summary": "did it",
        "criteria": [done()],
        "pr_url": "",
        "lessons": ["tokens are compared in UTC here"],
        "quirks": [],
        "no_lessons_reason": "",
        **overrides,
    }
    return tasks.finish(store, settings, number, who, cwd, tasks.Submission(**arguments))


def force(store, number, status, claim=True):
    claim_doc = {
        "kind": "work",
        "holder": "A",
        "worktree": "",
        "run": None,
        "token": "tok",
        "at": 0,
        "expires": time.time() + 999,
    }
    store.collection("tasks").update_one(
        {"_id": f"{P}#T{number}"}, {"$set": {"status": status, "claim": claim_doc if claim else None}}
    )
    return tasks.get(store, P, number)


# ------------------------------------------------------------------ creating


def test_add_links_new_and_existing_tasks(store, settings):
    [one] = add(store, settings)
    two, three = add(store, settings, spec("b", ref="b", depends_on=["T1"]), spec("c", depends_on=["b", "1"]))
    assert (one, two, three) == (1, 2, 3)
    assert tasks.get(store, P, 3)["depends_on"] == [1, 2]
    assert [t["number"] for t in tasks.ready(store, P)] == [1]


@pytest.mark.parametrize(
    "specs, why",
    [
        ([spec(criteria=[" "])], "no acceptance criteria"),
        ([spec(depends_on=["T9"])], "neither a task nor a ref"),
        ([spec("a", ref="a", depends_on=["b"]), spec("b", ref="b", depends_on=["a"])], "circle"),
        ([spec("a", ref="a"), spec("b", ref="a")], "share a ref"),
    ],
)
def test_add_refuses_and_creates_nothing(store, settings, specs, why):
    with pytest.raises(WorkbenchError, match=why):
        add(store, settings, *specs)
    assert store.collection("tasks").count_documents({}) == 0


def test_gate_defaults(store, settings):
    (plain,) = add(store, settings)
    (gated,) = add(store, settings, spec(gates={"approval": True}), unattended=True)
    assert tasks.get(store, P, plain)["gates"] == {"approval": False, "review": False, "ship": False}
    assert tasks.get(store, P, gated)["gates"] == {"approval": True, "review": False, "ship": True}


# ------------------------------------------------------------------ transitions

MOVE_COUNT = 21  # so that a change to the rules is always deliberate
EVERY = [*tasks.OPEN, "done", "dropped"]


def test_every_status_pair(store, settings):
    (number,) = add(store, settings)
    allowed = set()
    for from_status, target in itertools.product(EVERY, EVERY):
        task = force(store, number, from_status)
        try:
            tasks.move(store, task, target)
            allowed.add((from_status, target))
        except WorkbenchError:
            assert tasks.get(store, P, number)["status"] == from_status
    assert allowed == tasks.MOVES
    assert len(allowed) == MOVE_COUNT


def test_move_needs_the_current_claim_and_status(store, settings):
    (number,) = add(store, settings)
    task = force(store, number, "doing")
    with pytest.raises(WorkbenchError, match="changed by someone else"):
        tasks.move(store, task, "todo", token="old")
    force(store, number, "blocked")
    with pytest.raises(WorkbenchError, match="changed by someone else"):
        tasks.move(store, task, "todo", token="tok")


@pytest.mark.parametrize(
    "decision, from_status, target", [(d, f or "review", t) for d, (f, t) in tasks.DECISIONS.items()]
)
def test_decisions(store, settings, decision, from_status, target):
    (number,) = add(store, settings)
    force(store, number, from_status, claim=False)
    if decision in tasks.NEEDS_TEXT:
        with pytest.raises(WorkbenchError, match="needs text"):
            tasks.decide(store, settings, number, decision, "")
    tasks.decide(store, settings, number, decision, "because")
    assert tasks.get(store, P, number)["status"] == target
    assert "because" in store.notes(P, number, 1)[0]["text"]
    with pytest.raises(WorkbenchError):
        tasks.decide(store, settings, number, decision, "again")


# ------------------------------------------------------------------ claims


def _claim(uri, db, root, who, start, out):  # noqa: PLR0913, PLR0917
    store, settings = Store(uri, db), config.load(root)
    start.wait()
    try:
        tasks.claim(store, settings, 1, who, "")
        out.put(who)
    except WorkbenchError:
        out.put(None)


def test_parallel_processes_claiming_one_task_exactly_one_wins(store, settings, dbname, repo):
    add(store, settings)
    ctx = multiprocessing.get_context("spawn")
    start, out = ctx.Event(), ctx.Queue()
    processes = [ctx.Process(target=_claim, args=(URI, dbname, repo, f"s{i}", start, out)) for i in range(6)]
    for process in processes:
        process.start()
    time.sleep(3)
    start.set()
    got = [out.get(timeout=60) for _ in processes]
    for process in processes:
        process.join()
    winners = [g for g in got if g]
    assert len(winners) == 1
    assert tasks.get(store, P, 1)["claim"]["holder"] == winners[0]


def test_claiming_waits_for_dependencies(store, settings):
    add(store, settings, spec("a", ref="a"), spec("b", depends_on=["a"]))
    with pytest.raises(WorkbenchError, match="waits for T1"):
        tasks.claim(store, settings, 2, "A", "")
    force(store, 1, "done", claim=False)
    assert tasks.claim(store, settings, 2, "A", "")["status"] == "doing"


def test_an_expired_claim_is_the_holders_until_someone_takes_it(store, settings, repo):
    (number,) = add(store, settings)
    tasks.claim(store, settings, number, "A", "")
    with pytest.raises(WorkbenchError, match="another session"):
        tasks.claim(store, settings, number, "B", "")
    late = {"$set": {"claim.expires": time.time() - 1}}
    store.collection("tasks").update_one({}, late)
    tasks.update(store, settings, number, "A", repo, "progress", "late but fine", [], False)  # renews
    with pytest.raises(WorkbenchError):
        tasks.claim(store, settings, number, "B", "")
    store.collection("tasks").update_one({}, late)
    assert [t["number"] for t in tasks.ready(store, P)] == [number]
    assert tasks.claim(store, settings, number, "B", "")["claim"]["holder"] == "B"
    with pytest.raises(WorkbenchError, match="don't hold"):
        tasks.update(store, settings, number, "A", repo, "progress", "too late", [], False)


def test_take_over_and_reclaim(store, settings):
    (number,) = add(store, settings)
    first = tasks.claim(store, settings, number, "A", "")
    assert tasks.claim(store, settings, number, "A", "")["claim"]["token"] == first["claim"]["token"]
    assert tasks.claim(store, settings, number, "B", "", take_over=True)["claim"]["holder"] == "B"


# ------------------------------------------------------------------ working and finishing


def test_progress_keeps_criteria_text_and_records_evidence(store, settings, repo):
    (number,) = add(store, settings, spec(criteria=["one", "two"]))
    tasks.claim(store, settings, number, "A", "")
    tasks.update(store, settings, number, "A", repo, "progress", "half way", [done("c1")], False)
    task = tasks.get(store, P, number)
    assert [(c["text"], c["met"]) for c in task["criteria"]] == [("one", True), ("two", False)]
    assert "half way" in views.brief(store, settings, task)
    with pytest.raises(WorkbenchError, match="no criterion c9"):
        tasks.update(store, settings, number, "A", repo, "progress", "x", [done("c9")], False)


def test_propose_approve_and_approval_gate(store, settings, repo):
    approve_checks(store, settings)
    (number,) = add(store, settings, spec(gates={"approval": True}))
    tasks.claim(store, settings, number, "A", "")
    tasks.verify(store, settings, number, "A", repo)
    with pytest.raises(WorkbenchError, match="plan isn't approved"):
        finish(store, settings, number, repo)
    tasks.update(store, settings, number, "A", repo, "propose", "do it this way", [], False)
    assert tasks.get(store, P, number)["claim"] is None
    tasks.decide(store, settings, number, "approve", "")
    tasks.claim(store, settings, number, "A", "")
    assert "do it this way" in views.brief(store, settings, tasks.get(store, P, number))
    assert "done" in finish(store, settings, number, repo)


def test_finish_lists_everything_missing_at_once(store, settings, repo):
    approve_checks(store, settings)
    (number,) = add(store, settings)
    tasks.claim(store, settings, number, "A", "")
    tasks.verify(store, settings, number, "A", repo)
    (repo / "a.txt").write_text("two\n")
    commit(repo)
    (repo / "new.txt").write_text("x")
    with pytest.raises(WorkbenchError) as error:
        finish(store, settings, number, repo, criteria=[], lessons=[])
    for part in ("isn't clean", "but HEAD is", "no evidence for c1", "at least one lesson"):
        assert part in str(error.value)
    assert tasks.get(store, P, number)["status"] == "doing"


def test_finish_succeeds_and_repeats_its_result(store, settings, repo):
    approve_checks(store, settings)
    first, second = add(store, settings, spec("a", ref="a"), spec("b", depends_on=["a"]))
    tasks.claim(store, settings, first, "A", "")
    with pytest.raises(WorkbenchError, match="haven't run"):
        finish(store, settings, first, repo)
    assert tasks.verify(store, settings, first, "A", repo).startswith("passed")
    out = finish(store, settings, first, repo)
    assert "T1 is done" in out and "now ready: T2" in out and "1 lessons saved" in out
    assert finish(store, settings, first, repo, lessons=["something else entirely"]) == out
    assert store.collection("memories").count_documents({}) == 1
    with pytest.raises(WorkbenchError):
        finish(store, settings, first, repo, who="B")


def test_needs_owner_counts_as_evidence_but_not_as_met(store, settings, repo):
    approve_checks(store, settings)
    (number,) = add(store, settings)
    tasks.claim(store, settings, number, "A", "")
    tasks.verify(store, settings, number, "A", repo)
    assert "user still has to check c1" in finish(store, settings, number, repo, criteria=[done(needs_owner=True)])
    assert tasks.get(store, P, number)["criteria"][0]["met"] is False


def test_checks_need_approval_again_after_an_edit(store, settings, repo):
    (number,) = add(store, settings)
    tasks.claim(store, settings, number, "A", "")
    with pytest.raises(WorkbenchError, match="aren't the ones the user approved"):
        tasks.verify(store, settings, number, "A", repo)
    approve_checks(store, settings)
    tasks.verify(store, settings, number, "A", repo)
    path = repo / config.CONFIG
    path.write_text(path.read_text().replace("git --version", "git --help"))
    commit(repo)
    with pytest.raises(WorkbenchError, match="aren't the ones the user approved"):
        tasks.verify(store, config.load(repo), number, "A", repo)
    with pytest.raises(WorkbenchError, match="aren't the ones the user approved"):
        finish(store, config.load(repo), number, repo)


def test_verify_needs_a_commit_and_reports_only_failures(store, settings, repo):
    settings.checks = ["git --version", "git nonsense"]
    approve_checks(store, settings)
    (number,) = add(store, settings)
    tasks.claim(store, settings, number, "A", "")
    (repo / "x").write_text("x")
    with pytest.raises(WorkbenchError, match="commit your work first"):
        tasks.verify(store, settings, number, "A", repo)
    commit(repo)
    out = tasks.verify(store, settings, number, "A", repo)
    assert "1 of 2 checks FAILED" in out and "nonsense" in out and "git --version" not in out
    with pytest.raises(WorkbenchError, match="checks failed"):
        finish(store, settings, number, repo)


def test_verify_rejects_work_done_while_the_checks_ran(store, settings, repo):
    settings.checks = ["git rm -q --cached a.txt"]  # stands in for the caller editing a tracked file
    approve_checks(store, settings)
    (number,) = add(store, settings)
    tasks.claim(store, settings, number, "A", "")
    with pytest.raises(WorkbenchError, match="files changed while"):
        tasks.verify(store, settings, number, "A", repo)
    assert tasks.get(store, P, number)["checks"] is None


def test_ship_gate_and_checkpoint(store, settings, repo):
    approve_checks(store, settings)
    (number,) = add(store, settings, spec(gates={"ship": True}))
    tasks.claim(store, settings, number, "A", "")
    with pytest.raises(WorkbenchError, match="never pushes to main"):
        tasks.update(store, settings, number, "A", repo, "progress", "x", [], True)
    git(repo, "checkout", "-qb", "wb/T1")
    (repo / "a.txt").write_text("mine\n")
    commit(repo)
    tasks.verify(store, settings, number, "A", repo)
    with pytest.raises(WorkbenchError) as error:
        finish(store, settings, number, repo)
    assert "no pr_url" in str(error.value) and "isn't at HEAD" in str(error.value)
    assert "pushed wb/T1" in tasks.update(store, settings, number, "A", repo, "progress", "x", [], True)
    # someone changes the same line on main
    git(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text("theirs\n")
    commit(repo)
    git(repo, "push", "-q", "origin", "HEAD:main")
    git(repo, "checkout", "-q", "wb/T1")
    with pytest.raises(WorkbenchError, match="conflicts with main"):
        finish(store, settings, number, repo, pr_url="https://x/1")
    git(repo, "merge", "-q", "-X", "ours", "origin/main")
    tasks.verify(store, settings, number, "A", repo)
    tasks.update(store, settings, number, "A", repo, "progress", "merged", [], True)
    assert "ready for the user to ship" in finish(store, settings, number, repo, pr_url="https://x/1")


def test_a_ticket_belongs_to_one_task(store, settings):
    first, second = add(store, settings), add(store, settings)
    ticket = {"vendor": "jira", "key": "ABC-12", "url": ""}
    tasks.link(store, settings, *first, ticket)
    tasks.link(store, settings, *first, ticket)  # again: no error
    with pytest.raises(WorkbenchError, match="already linked to T1"):
        tasks.link(store, settings, *second, ticket)
    assert "ticket jira ABC-12" in views.brief(store, settings, tasks.get(store, P, *first))
    tasks.link(store, settings, *first, None)
    tasks.link(store, settings, *second, ticket)
    assert "ticket" not in views.brief(store, settings, tasks.get(store, P, *first))

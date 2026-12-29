"""Unattended runs: handing out jobs, an agent's life with one, and reviews."""

from __future__ import annotations

import json
import multiprocessing
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import guard
import pytest
from conftest import URI, commit, git
from test_server import talk
from test_tasks import P, add, approve_checks, finish, force, spec
from test_worktrees import agent_worktree

from workbench import board, config, run_state, summary, tasks, views
from workbench.exceptions import WorkbenchError
from workbench.store import Store

RISKY = {"review": True}


@pytest.fixture
def run(store, settings):
    approve_checks(store, settings)
    return tasks.begin(store, settings, "S1", 2, 1)["name"]


def fill(store, settings, run, *ended):
    return tasks.fill(store, settings, run, list(ended))


def started(answer) -> list[str]:
    return [job["task"] for job in answer["dispatch"]]


def open_as(store, settings, repo, job, agent) -> tuple[Path, str, str]:
    """An agent starts: its worktree, the name it holds the claim under, and what it is told."""
    path = agent_worktree(repo, agent)
    task, said = tasks.open_job(store, settings, int(job["task"][1:]), job["job"], tasks.Agent(agent, path))
    return path, config.norm(path), said + "\n" + views.brief(store, settings, task)


def do_work(store, settings, number, path, who, text="work\n"):  # noqa: PLR0913, PLR0917
    """A worker's whole job, up to task_finish."""
    (path / "b.txt").write_text(text)
    commit(path)
    tasks.update(store, settings, number, who, path, "progress", "did it", [], True)
    tasks.verify(store, settings, number, who, path)
    return finish(store, settings, number, path, who, pr_url="https://x/1")


def give_review(store, settings, number, path, who, verdict="pass", findings=()):  # noqa: PLR0913, PLR0917
    return tasks.review(store, settings, number, who, path, tasks.Review(verdict, "looked at it", list(findings)))


MAJOR = {"severity": "major", "where": "b.txt:1", "text": "it breaks on empty input"}
MINOR = {"severity": "minor", "where": "", "text": "a clearer name"}


# ------------------------------------------------------------------ handing out jobs


def test_free_slots_are_filled_and_the_rest_waits(store, settings, run):
    add(
        store,
        settings,
        spec("a", ref="a"),
        spec("b"),
        spec("c", priority=1),
        spec("d", depends_on=["a"]),
        unattended=True,
    )
    add(store, settings, spec("by hand"))
    answer = fill(store, settings, run)
    assert answer["verdict"] == "ok" and started(answer) == ["T3", "T1"]
    assert [(job["task"], job["kind"]) for job in answer["running"]] == [("T1", "work"), ("T3", "work")]
    assert {job["job"] for job in answer["running"]} == {job["job"] for job in answer["dispatch"]}
    assert answer["waiting"] == {
        "for a free worker": ["T2"],
        "for other tasks": ["T4"],
        "not for runs, no ship gate": ["T5"],
    }
    job = answer["dispatch"][0]
    assert job["agent"] == "workbench:worker" and job["model"] == "sonnet" and job["job"] in job["prompt"]
    assert started(fill(store, settings, run)) == []


def test_reviews_come_first_then_returned_work_then_new(store, settings, run):
    new, returned, planned, review = add(store, settings, *[spec(t) for t in "abcd"], unattended=True)
    store.collection("tasks").update_one({"number": returned}, {"$set": {"commit": "abc"}})
    store.collection("tasks").update_one({"number": planned}, {"$set": {"plan.approved_rev": 1}})
    force(store, review, "review", claim=False)
    answer = fill(store, settings, run)
    assert started(answer) == [f"T{review}", f"T{returned}"]
    assert answer["dispatch"][0]["agent"] == "workbench:reviewer"
    assert tasks.get(store, P, review)["status"] == "review"
    assert answer["waiting"]["for a free worker"] == [f"T{planned}", f"T{new}"]


def test_nothing_starts_after_the_time_limit(store, settings, run):
    add(store, settings, unattended=True)
    for change, verdict in (({"ends": time.time() - 1}, "wrap"), ({"active": False}, "ended")):
        store.collection("runs").update_one({}, {"$set": change})
        answer = fill(store, settings, run)
        assert answer["verdict"] == verdict and not answer["dispatch"]


def test_a_project_has_one_active_run(store, settings, run):
    with pytest.raises(WorkbenchError, match="already has an active run"):
        tasks.begin(store, settings, "S2", 1, 1)
    store.collection("runs").update_one({}, {"$set": {"active": False}})
    assert tasks.begin(store, settings, "S2", 1, 1)["name"] != run
    with pytest.raises(WorkbenchError, match="no run R9"):
        fill(store, settings, "R9")


def test_a_run_leaves_an_idle_sessions_task_alone(store, settings, run):
    (number,) = add(store, settings, unattended=True)
    tasks.claim(store, settings, number, "A", "")
    store.collection("tasks").update_one({}, {"$set": {"claim.expires": 0}})
    assert not started(fill(store, settings, run))
    store.collection("tasks").update_one({}, {"$set": {"claim.run": "R0"}})  # left over from an earlier run
    assert started(fill(store, settings, run)) == ["T1"]


WORKERS, ROUNDS = 3, 8


def _churn(uri, db, root, start, out):
    """Fill the run, note how many jobs run, end one's own jobs, again and again."""
    store, settings, most, jobs = Store(uri, db), config.load(root), 0, 0
    store.collection("tasks")
    start.wait()
    for _ in range(ROUNDS):
        mine = tasks.fill(store, settings, "R1", [])["dispatch"]
        most = max(most, store.collection("tasks").count_documents({"claim.run": "R1"}))
        jobs += len(mine)
        time.sleep(0.02)
        for job in mine:
            store.collection("tasks").update_one(
                {"claim.token": job["job"]}, {"$set": {"status": "ship", "claim": None}}
            )
    out.put((most, jobs))


def test_parallel_processes_never_exceed_the_workers(store, settings, dbname, repo):
    numbers = add(store, settings, *[spec(f"t{i}") for i in range(60)], unattended=True)
    for number in numbers[:10]:
        force(store, number, "review", claim=False)
    approve_checks(store, settings)
    tasks.begin(store, settings, "S1", WORKERS, 1)
    ctx = multiprocessing.get_context("spawn")
    start, out = ctx.Event(), ctx.Queue()
    processes = [ctx.Process(target=_churn, args=(URI, dbname, repo, start, out)) for _ in range(5)]
    for process in processes:
        process.start()
    time.sleep(3)
    start.set()
    results = [out.get(timeout=60) for _ in processes]
    for process in processes:
        process.join()
    assert max(most for most, _ in results) == WORKERS
    handed_out = sum(jobs for _, jobs in results)
    assert handed_out > WORKERS
    assert handed_out == store.collection("events").count_documents({"event": "claimed", "run": "R1"})
    assert handed_out == store.collection("tasks").count_documents({"status": "ship"})  # none was handed out twice


# ------------------------------------------------------------------ an agent and its job


def test_only_the_agent_with_the_code_gets_the_job(store, settings, repo, run):
    add(store, settings, spec("a"), spec("b"), unattended=True)
    one, two = fill(store, settings, run)["dispatch"]
    with pytest.raises(WorkbenchError, match="isn't your job"):
        open_as(store, settings, repo, {**one, "job": two["job"]}, "a1")
    path, who, _ = open_as(store, settings, repo, one, "a2")
    with pytest.raises(WorkbenchError, match="another agent already"):
        open_as(store, settings, repo, one, "a3")
    with pytest.raises(WorkbenchError, match="don't hold T2"):
        tasks.update(store, settings, 2, who, path, "progress", "x", [], False)


def test_a_session_can_not_use_a_job_code_on_the_users_checkout(store, settings, repo, run):
    add(store, settings, unattended=True)
    (job,) = fill(store, settings, run)["dispatch"]
    with pytest.raises(WorkbenchError, match="not an agent's worktree"):
        tasks.open_job(store, settings, 1, job["job"], tasks.Agent("", repo))
    assert tasks.get(store, P, 1)["claim"]["holder"] == ""


def test_opening_again_never_resets_the_work(store, settings, repo, run):
    add(store, settings, unattended=True)
    (job,) = fill(store, settings, run)["dispatch"]
    path, _, _ = open_as(store, settings, repo, job, "a1")
    (path / "b.txt").write_text("half\n")
    _, said = tasks.open_job(store, settings, 1, job["job"], tasks.Agent("a1", path))
    assert not said and (path / "b.txt").read_text() == "half\n"


def test_worktrees_are_prepared_at_the_same_time(store, settings, repo, run):
    count = 6
    store.collection("runs").update_one({}, {"$set": {"workers": count}})
    add(store, settings, *[spec(f"t{i}") for i in range(count)], unattended=True)
    jobs = fill(store, settings, run)["dispatch"]
    paths = [agent_worktree(repo, f"a{i}") for i in range(count)]

    def start(index: int) -> str:
        path, job = paths[index], jobs[index]
        number, agent = int(job["task"][1:]), f"a{index}"
        return tasks.open_job(store, settings, number, job["job"], tasks.Agent(agent, path))[1]

    with ThreadPoolExecutor(count) as pool:
        assert all("newest origin/main" in said for said in pool.map(start, range(count)))


def test_a_killed_worker_is_replaced_and_its_checkpoint_kept(store, settings, repo, run):
    add(store, settings, unattended=True)
    (first,) = fill(store, settings, run)["dispatch"]
    path, who, _ = open_as(store, settings, repo, first, "a1")
    (path / "b.txt").write_text("half\n")
    commit(path)
    assert "pushed wb/T1" in tasks.update(store, settings, 1, who, path, "progress", "half way", [], True)
    (second,) = fill(store, settings, run, first["job"])["dispatch"]
    path, _, said = open_as(store, settings, repo, second, "a2")
    assert (path / "b.txt").read_text() == "half\n" and "half way" in said and "earlier work from wb/T1" in said
    with pytest.raises(WorkbenchError, match="don't hold"):
        tasks.update(store, settings, 1, who, path, "progress", "still here", [], False)
    assert not fill(store, settings, run, second["job"])["dispatch"]
    task = tasks.get(store, P, 1)
    assert task["status"] == "blocked" and "2 agents ended" in task["blocked_reason"]


def test_a_silent_job_is_given_up_when_its_claim_runs_out(store, settings, run):
    add(store, settings, unattended=True)
    (first,) = fill(store, settings, run)["dispatch"]
    store.collection("tasks").update_one({}, {"$set": {"claim.expires": 0}})
    (second,) = fill(store, settings, run)["dispatch"]
    assert second["job"] != first["job"]


# ------------------------------------------------------------------ reviews


def test_work_goes_through_review_and_back(store, settings, repo, run):
    add(store, settings, spec(gates=RISKY), unattended=True)
    (work,) = fill(store, settings, run)["dispatch"]
    path, who, _ = open_as(store, settings, repo, work, "a1")
    assert "waiting for review" in do_work(store, settings, 1, path, who)
    # the worker's end is reported only after its review has started: that must not end the review
    (review,) = fill(store, settings, run)["dispatch"]
    assert not fill(store, settings, run, work["job"])["dispatch"]
    checkout, reviewer, _ = open_as(store, settings, repo, review, "b1")
    assert git(checkout, "rev-parse", "HEAD") == git(path, "rev-parse", "HEAD")
    with pytest.raises(WorkbenchError, match="is for review, not work"):
        finish(store, settings, 1, checkout, reviewer)
    assert "it is now todo" in give_review(store, settings, 1, checkout, reviewer, "changes", [MAJOR])

    (again,) = fill(store, settings, run)["dispatch"]
    path, who, said = open_as(store, settings, repo, again, "a2")
    assert "major, b.txt:1: it breaks on empty input" in said and (path / "b.txt").exists()
    do_work(store, settings, 1, path, who, "better\n")
    (review,) = fill(store, settings, run)["dispatch"]
    checkout, reviewer, _ = open_as(store, settings, repo, review, "b2")
    assert "it is now ship" in give_review(store, settings, 1, checkout, reviewer, "pass", [MINOR])
    assert "changes asked" not in views.brief(store, settings, tasks.get(store, P, 1))
    events = store.collection("events").distinct("event", {"run": run})
    assert {"claimed", "progress", "verified", "finished", "reviewed"} <= set(events)


@pytest.fixture
def under_review(store, settings, repo, run):
    """A task whose reviewer has just opened it: the reviewer's checkout and name."""
    add(store, settings, spec(gates=RISKY), unattended=True)
    (work,) = fill(store, settings, run)["dispatch"]
    path, who, _ = open_as(store, settings, repo, work, "a1")
    do_work(store, settings, 1, path, who)
    (review,) = fill(store, settings, run)["dispatch"]
    return open_as(store, settings, repo, review, "b1")[:2]


@pytest.mark.parametrize(
    "verdict, findings, why",
    [
        ("changes", [], "at least one blocker or major"),
        ("changes", [MINOR], "at least one blocker or major"),
        ("changes", [{**MAJOR, "where": "b.txt"}], "path:line"),
        ("pass", [MAJOR], "can't have blocker or major"),
    ],
)
def test_a_review_must_make_sense(store, settings, under_review, verdict, findings, why):  # noqa: PLR0913, PLR0917
    with pytest.raises(WorkbenchError, match=why):
        give_review(store, settings, 1, *under_review, verdict, findings)
    assert tasks.get(store, P, 1)["status"] == "review"


def test_a_review_counts_only_for_the_head_of_the_branch(store, settings, under_review):
    path, who = under_review
    old = git(path, "rev-parse", "HEAD")
    (path / "b.txt").write_text("pushed meanwhile\n")
    commit(path)
    git(path, "push", "-q", "origin", "HEAD:wb/T1")
    with pytest.raises(WorkbenchError, match="checks never ran"):
        give_review(store, settings, 1, path, who)
    git(path, "checkout", "-q", old)
    with pytest.raises(WorkbenchError, match="isn't the head of wb/T1"):
        give_review(store, settings, 1, path, who, "changes", [MAJOR])


def test_too_many_reviews_block_the_task(store, settings, under_review):
    settings.review_rounds = 1
    assert "it is now blocked" in give_review(store, settings, 1, *under_review, "changes", [MAJOR])
    assert "looked at it" in tasks.get(store, P, 1)["blocked_reason"]
    tasks.decide(store, settings, 1, "unblock", "")
    assert tasks.get(store, P, 1)["review"]["rounds"] == 0


# ------------------------------------------------------------------ through the guard and the server


def test_the_guard_supplies_the_agents_id(repo):
    def opened(**payload):
        tool_input = {"task": 1, "worktree": str(repo), "agent": "forged"}
        call = {"tool_name": config.TOOL_PREFIX + "task_open", "tool_input": tool_input, "cwd": str(repo)}
        return guard.decide({**call, "session_id": "S1", **payload})["updatedInput"]

    assert opened(agent_id="a1", agent_type="workbench:worker")["agent"] == "a1"
    assert opened()["agent"] == ""


def test_a_job_through_the_server(store, settings, repo, run):
    add(store, settings, unattended=True)
    path = agent_worktree(repo, "a1")

    async def steps(call, session):
        err, text = await call("task_claim", run=run, worktree=str(repo), session="S1")
        (job,) = json.loads(text)["dispatch"]
        assert not err and job["task"] == "T1"
        err, text = await call("task_open", task=1, worktree=str(path), agent="a1")
        assert err and "isn't your job" in text
        err, text = await call("task_open", task=1, job=job["job"], worktree=str(path), agent="a1")
        assert (
            not err and text.startswith("Your checkout is at") and "pushes to wb/T1" in text and "c1: it works" in text
        )
        assert not (await call("task_update", task=1, action="progress", text="going", worktree=str(path)))[0]
        err, text = await call("task_review", task=1, verdict="pass", summary="s", worktree=str(path))
        assert err and "is for work, not review" in text

    talk(steps)


def test_putting_a_job_down_counts_only_while_the_run_goes_on(store, settings, repo, run):
    add(store, settings, unattended=True)

    def put_down(agent):
        (job,) = fill(store, settings, run)["dispatch"]
        path, who, _ = open_as(store, settings, repo, job, agent)
        return lambda: tasks.update(store, settings, 1, who, path, "release", "half way", [], False)

    assert "now todo" in put_down("a1")()
    late = put_down("a2")
    store.collection("runs").update_one({}, {"$set": {"ends": 0}})
    assert "now todo" in late()
    store.collection("runs").update_one({}, {"$set": {"ends": time.time() + 99}})
    assert "now todo" in put_down("a3")()
    assert "now blocked" in put_down("a4")()


# ------------------------------------------------------------------ the run as a whole


def test_the_summary_covers_the_whole_run(store, settings, repo, run):
    specs = [spec("Ship me", ref="a"), spec("Give me up"), spec("After", depends_on=["a"])]
    add(store, settings, *specs, unattended=True)
    first, second = fill(store, settings, run)["dispatch"]
    path, who, _ = open_as(store, settings, repo, first, "a1")
    do_work(store, settings, 1, path, who)
    (retry,) = fill(store, settings, run, first["job"], second["job"])["dispatch"]
    active = tasks.find(store, P)
    tasks.record_usage(store, active, {first["job"]: 1000, second["job"]: 500})
    with pytest.raises(WorkbenchError, match="no job nope"):
        tasks.record_usage(store, active, {"nope": 1})
    # the run began before midnight, two days ago
    long_ago = time.time() - 40 * 3600
    store.collection("runs").update_one({}, {"$set": {"started": long_ago}})
    store.collection("events").update_one({"event": "claimed"}, {"$set": {"at": long_ago}})
    ended = tasks.end(store, settings, tasks.find(store, P))
    out = summary.text(store, ended)
    assert "40.0 h, 2 workers" in out and "Ended because it was stopped" in out
    assert 'T1 "Ship me": merge https://x/1' in out and "T3 can't start until you have shipped T1" in out
    assert "continues these\n- T2" in out and "T2: an agent ended without submitting" in out
    assert "tokens are compared in UTC here" in out
    assert "1,500 tokens in 3 jobs. PARTIAL: 1 of them" in out
    assert tasks.get(store, P, 2)["claim"] is None and retry["task"] == "T2"
    assert summary.text(store, tasks.end(store, settings, ended)) == out  # ending again changes nothing


@pytest.mark.parametrize(
    "change, why",
    [({}, "no more tasks could start"), ({"wrapping": True}, "asked to wrap up"), ({"ends": 0}, "time limit")],
)
def test_why_a_run_ended(store, settings, run, change, why):
    store.collection("runs").update_one({}, {"$set": {"active": True, **change}})
    assert why in tasks.end(store, settings, tasks.find(store, P))["why"]
    assert run_state.read(settings.root)["verdict"] == "ended"


def test_wrapping_up_starts_nothing_new(store, settings, run):
    add(store, settings, unattended=True)
    tasks.wrap(store, settings, tasks.find(store, P))
    answer = fill(store, settings, run)
    assert answer["verdict"] == "wrap" and not answer["dispatch"]
    assert run_state.read(settings.root)["verdict"] == "wrap"


def test_wrapping_up_an_old_run_does_not_reach_a_newer_one(store, settings, run):
    old = tasks.end(store, settings, tasks.find(store, P))
    tasks.begin(store, settings, "S1", 1, 1)
    with pytest.raises(WorkbenchError, match="already ended"):
        tasks.wrap(store, settings, old)
    assert run_state.read(settings.root)["verdict"] == "ok"


def test_a_run_that_ends_while_jobs_are_handed_out_keeps_none(store, settings, run, monkeypatch):
    add(store, settings, unattended=True)
    real = tasks.runs.Board.read

    def end_first(*arguments):
        monkeypatch.setattr(tasks.runs.Board, "read", real)
        tasks.end(store, settings, tasks.find(store, P))
        return real(*arguments)

    monkeypatch.setattr(tasks.runs.Board, "read", end_first)
    answer = fill(store, settings, run)
    assert answer["verdict"] == "ended" and not answer["dispatch"] and not answer["running"]
    assert tasks.get(store, P, 1)["status"] == "todo"


def test_an_earlier_run_is_closed_but_a_busy_one_only_if_the_user_says_so(store, settings, run):
    add(store, settings, unattended=True)
    fill(store, settings, run)
    with pytest.raises(WorkbenchError, match="R1 is active.*with 1 jobs"):
        tasks.close_earlier(store, settings, False)
    old = {"$set": {"started": 0, "at": 0, "updated": 0}}
    for name in ("runs", "events", "tasks"):
        store.collection(name).update_many({}, old)
    assert tasks.close_earlier(store, settings, False)["name"] == run
    assert tasks.get(store, P, 1)["status"] == "todo"
    assert tasks.close_earlier(store, settings, False) is None
    tasks.begin(store, settings, "S1", 1, 1)
    assert tasks.close_earlier(store, settings, True)["name"] == "R2"


def test_a_run_through_the_server(store, settings, repo, tmp_path):
    add(store, settings, unattended=True)
    who = {"worktree": str(repo), "session": "S1"}

    async def steps(call, session):
        err, text = await call("run", action="start", workers=2, hours=1, **who)
        assert err and "aren't the ones the user approved" in text
        approve_checks(store, settings)
        assert (await call("run", action="status", **who))[0]
        err, text = await call("run", action="start", workers=2, hours=1, **who)
        assert not err and json.loads(text)["run"] == "R1" and "was opened in" in json.loads(text)["warning"]
        assert (await call("run", action="start", workers=0, hours=1, replace=True, **who))[0]
        assert json.loads((await call("run", action="status", **who))[1])["verdict"] == "ok"  # R1 wasn't ended for it
        (job,) = json.loads((await call("task_claim", run="R1", **who))[1])["dispatch"]
        (card,) = json.loads((await call("run", action="board", **who))[1])
        assert (card["key"], card["lane"]) == ("T1", "doing")
        (card,) = json.loads((await call("task_claim", run="R1", ended=[job["job"]], **who))[1])["cards"]
        assert (card["key"], card["position"]) == ("T1", 0)
        assert await call("run", action="usage", usage=[{"job": job["job"], "tokens": 7}], **who) == (False, "recorded")
        assert json.loads((await call("run", action="wrap", **who))[1])["verdict"] == "wrap"
        err, text = await call("run", action="end", **who)
        assert not err and "7 tokens in 2 jobs" in text
        assert (await call("run", action="end", run="R1", **who))[1] == text
        text = (await call("run", action="start", workers=1, hours=1, **who))[1]
        assert "earlier_run" not in json.loads(text)

    talk(steps, CLAUDE_PROJECT_DIR=str(tmp_path))


def test_the_guard_asks_before_a_run_is_replaced(repo):
    def decided(**payload):
        call = {"tool_name": config.TOOL_PREFIX + "run", "cwd": str(repo), "session_id": "S1"}
        return guard.decide({**call, "tool_input": {"action": "start"}, **payload})["permissionDecision"]

    assert decided() == "allow"
    assert decided(tool_input={"action": "start", "replace": True}) == "ask"
    assert decided(agent_id="a1", agent_type="workbench:worker") == "deny"


# ------------------------------------------------------------------ ticket posts


def linked(store, settings, number, key):
    tasks.link(store, settings, number, {"vendor": "github", "key": key, "url": f"https://x/{key}"})


def test_status_and_pull_request_link_are_handed_out_once(store, settings, repo, run):
    settings.ticket_posts = True
    add(store, settings, spec("One"), spec("No ticket"), unattended=True)
    linked(store, settings, 1, "42")
    answer = fill(store, settings, run)
    ticket = {"vendor": "github", "key": "42", "url": "https://x/42"}
    assert answer["ticket_posts"] == [{"task": "T1", "ticket": ticket, "status": "in progress"}]
    assert "ticket_posts" not in fill(store, settings, run)
    linked(store, settings, 1, "42")  # the same ticket again
    assert "ticket_posts" not in fill(store, settings, run)
    path, who, said = open_as(store, settings, repo, answer["dispatch"][0], "a1")
    assert "don't post to it" in said
    assert "ticket" not in do_work(store, settings, 1, path, who)
    (post,) = fill(store, settings, run)["ticket_posts"]
    assert post["comment"].startswith("Pull request: https://x/1\n") and "Claude on behalf of" in post["comment"]
    assert "ticket_posts" not in fill(store, settings, run)


def test_another_ticket_gets_its_own_posts(store, settings, run):
    settings.ticket_posts = True
    add(store, settings, unattended=True)
    linked(store, settings, 1, "42")
    assert fill(store, settings, run)["ticket_posts"]
    linked(store, settings, 1, "43")
    assert [post["ticket"]["key"] for post in fill(store, settings, run)["ticket_posts"]] == ["43"]


def test_nothing_is_posted_unless_the_project_opted_in(store, settings, repo, run):
    add(store, settings, unattended=True)
    linked(store, settings, 1, "42")
    assert "ticket_posts" not in fill(store, settings, run)
    assert not tasks.get(store, P, 1)["tracker"].get("posted")
    file = repo / config.CONFIG
    text = file.read_text(encoding="utf-8")
    for value, expected in (("true", True), ("false", False), ('"false"', False)):
        file.write_text(f"{text}[tickets]\nauto_post = {value}\n", encoding="utf-8")
        assert config.load(repo).ticket_posts is expected


def test_only_tasks_of_this_run_are_posted(store, settings, run):
    settings.ticket_posts = True
    add(store, settings, spec("Interactive"))
    linked(store, settings, 1, "42")
    tasks.claim(store, settings, 1, "S9", "")
    assert "without asking" in views.brief(store, settings, tasks.get(store, P, 1))
    assert "ticket_posts" not in fill(store, settings, run)


# ------------------------------------------------------------------ the board


def set_fields(store, number, **fields):
    store.collection("tasks").update_one({"_id": f"{P}#T{number}"}, {"$set": fields})


def test_every_status_has_a_card(store, settings, run):
    names = list(tasks.OPEN) + ["dropped"]
    add(
        store,
        settings,
        spec("todo", ref="first"),
        *(spec(name) for name in names[1:]),
        spec("waits", depends_on=["first"]),
        unattended=True,
    )
    for number, status in enumerate(names, 1):
        force(store, number, status=status)
    set_fields(store, 5, pr_url="https://x/pull/9", finished={"summary": "Built it. More."})
    tasks.link(store, settings, 5, {"vendor": "jira", "key": "ABC-1", "url": "https://t/ABC-1"})
    set_fields(store, 6, blocked_reason="Which colour?\nDetails")
    shown = {card["title"]: card for card in board.cards(store, tasks.find(store, P))}
    lanes = {title: card["lane"] for title, card in shown.items()}
    assert lanes == {
        **{"todo": "todo", "doing": "doing", "approval": "review", "review": "doing", "ship": "review"},
        **{"blocked": "blocked", "dropped": "done", "waits": "todo"},
    }
    assert shown["ship"]["summary"] == "Built it." and shown["blocked"]["summary"] == "Which colour?"
    assert [link["label"] for link in shown["ship"]["links"]] == ["PR 9", "ABC-1"]
    assert shown["waits"]["summary"] == "Waits for T1."


def test_a_card_keeps_its_position(store, settings, run):
    add(store, settings, spec("Merged long ago"), unattended=True)
    set_fields(store, 1, status="done", updated=time.time() - 9999)
    add(store, settings, spec("One"), spec("Two"), spec("Three"), unattended=True)
    first, _ = fill(store, settings, run)["dispatch"]
    force(store, 2, status="ship")
    tasks.decide(store, settings, 2, "shipped", "")
    add(store, settings, spec("New"), unattended=True)
    active = tasks.find(store, P)
    assert [card["key"] for card in board.cards(store, active)] == ["T2", "T3", "T4", "T5"]
    moved = board.changed(store, active, [first["job"]], ["T4"])
    assert [(card["position"], card["key"]) for card in moved] == [(0, "T2"), (2, "T4")]

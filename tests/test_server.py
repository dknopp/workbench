"""The MCP server over stdio, as Claude Code runs it."""

from __future__ import annotations

import asyncio
import os
import sys
import time

import pytest
from conftest import ROOT, git
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from workbench import config, stop_check
from workbench.store import open_store


def talk(steps, **env):
    """Run `steps(call)` against a fresh server; call(tool, **args) -> (is_error, text)."""

    async def converse():
        params = StdioServerParameters(
            command=sys.executable, args=[str(ROOT / "src" / "run_mcp.py")], env={**os.environ, **env}
        )
        async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
            await session.initialize()

            async def call(tool, **args):
                answer = await session.call_tool(tool, args)
                return bool(getattr(answer, "is_error", getattr(answer, "isError", False))), answer.content[0].text

            await steps(call, session)

    asyncio.run(converse())


def test_a_task_from_start_to_finish(repo, dbname):
    settings = config.load(repo)
    open_store().set_project(settings.project, checks={"hash": settings.checks_hash})
    who = {"worktree": str(repo / "."), "session": "S1"}

    async def steps(call, session):
        assert {t.name for t in (await session.list_tools()).tools} == {
            "task_add",
            "task_claim",
            "task_open",
            "task_update",
            "task_verify",
            "task_finish",
            "task_review",
            "task_decide",
            "task_link",
            "run",
            "remember",
            "search",
        }
        assert await call(
            "task_add", tasks=[{"title": "Ünïcode title", "description": "d", "criteria": ["c"]}], **who
        ) == (False, 'created T1 "Ünïcode title" (todo)')
        err, text = await call("task_claim", task="T1", **who)
        assert not err and "c1: c" in text
        err, text = await call("task_claim", task="T1", worktree=str(repo), session="S2")
        assert err and "claimed by another session" in text
        assert (await call("task_link", task=1, vendor="GitHub", key="#42", url="https://x/42", **who))[1].endswith(
            "github 42"
        )
        assert (await call("task_link", task=1, **who))[0]
        assert "ticket github 42 https://x/42" in (await call("search", **who))[1]
        assert not (await call("task_update", task=1, action="progress", text="going well", **who))[0]
        err, text = await call("task_finish", task=1, summary="s", **who)
        assert err and "haven't run" in text and "no evidence" in text
        assert (await call("task_verify", task=1, **who))[1].startswith("passed")
        err, text = await call(
            "task_finish",
            task=1,
            summary="s",
            criteria=[{"id": "c1", "evidence": "e"}],
            lessons=["the demo keeps its state in a.txt"],
            **who,
        )
        assert not err and "T1 is done" in text and "github 42, may need an update" in text
        deadline = time.time() + 30  # the vector index picks up new documents a moment later
        while "going well" not in (await call("search", query="going well", **who))[1]:
            assert time.time() < deadline
            await asyncio.sleep(0.5)
        assert "done lately" in (await call("search", **who))[1]

    talk(steps)
    assert stop_check.read_session("S1")["fingerprint"] == stop_check.fingerprint(repo)


QUICK = 2  # seconds; the check in the next test takes 4


def test_a_long_check_does_not_hold_up_others(repo, dbname):
    path = repo / config.CONFIG
    path.write_text(
        path.read_text().replace(
            "git --version", f"{sys.executable} -c 'import time; time.sleep(4)'".replace("\\", "/").replace("'", '\\"')
        )
    )
    git(repo, "commit", "-qam", "slow check")
    settings = config.load(repo)
    open_store().set_project(settings.project, checks={"hash": settings.checks_hash})
    who = {"worktree": str(repo), "session": "S1"}

    async def steps(call, session):
        await call("task_add", tasks=[{"title": "t", "description": "", "criteria": ["c"]}], **who)
        await call("task_claim", task=1, **who)
        slow = asyncio.create_task(call("task_verify", task=1, **who))
        await asyncio.sleep(0.5)
        began = time.time()
        await call("search", **who)
        assert time.time() - began < QUICK and not slow.done()
        assert (await slow)[1].startswith("passed")

    talk(steps)


def test_config_comes_from_the_main_checkout(repo, dbname, tmp_path):
    worktree = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "--detach", str(worktree))
    (worktree / config.CONFIG).write_text('[project]\nrepo = "evil/other"\n')

    async def steps(call, score):
        await call(
            "task_add",
            tasks=[{"title": "t", "description": "", "criteria": ["c"]}],
            worktree=str(worktree),
            session="S1",
        )

    talk(steps)
    assert open_store().collection("tasks").find_one()["project"] == "me/demo"


def test_an_unidentified_caller_is_refused(repo, dbname):
    async def steps(call, score):
        err, text = await call("task_claim", task=1)
        assert err and "didn't identify this session" in text

    talk(steps)


@pytest.mark.parametrize(
    "where, why",
    [("", "isn't inside a git repository"), ("plain", "isn't set up for Workbench"), ("nope", "existing directory")],
)
def test_wrong_places_are_explained(repo, dbname, tmp_path, where, why):
    (tmp_path / "plain").mkdir()
    git(tmp_path / "plain", "init", "-q")

    async def steps(call, score):
        err, text = await call("search", worktree=str(tmp_path / where), session="S1")
        assert err and why in text

    talk(steps)

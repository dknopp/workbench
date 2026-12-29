"""The hooks as Claude Code runs them: JSON on stdin, decisions on stdout."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import context
import guard
import pytest
import stopcheck
from conftest import ROOT, git

from workbench import config, stop_check, tasks

T = config.TOOL_PREFIX


def hook(name, payload, **env) -> str:
    stdin_bytes = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    result = subprocess.run(
        [sys.executable, str(ROOT / "hooks" / name)],
        input=stdin_bytes,
        capture_output=True,
        cwd=ROOT.anchor,
        check=False,
        env={**os.environ, **env},
    )
    assert result.returncode == 0 and not result.stderr, result.stderr
    return result.stdout.decode("utf-8")


def ask(tool, tool_input, cwd, **overrides):
    return guard.decide({"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd), "session_id": "S1", **overrides})


AGENT = {"agent_id": "a1", "agent_type": "workbench:worker"}


def test_guard_fills_in_the_main_session(repo):
    verdict = ask(T + "task_update", {"task": 1, "text": "é"}, repo / "sub")
    assert verdict["permissionDecision"] == "allow"
    assert verdict["updatedInput"] == {"task": 1, "text": "é", "session": "S1", "worktree": str(repo / "sub")}
    assert ask(T + "task_open", {"task": 1, "session": "forged"}, repo)["updatedInput"]["session"] == "S1"


@pytest.mark.parametrize(
    "tool, tool_input",
    [
        ("task_decide", {"task": 3, "decision": "approve"}),
        ("task_decide", {"task": 3, "decision": "drop"}),
        ("task_claim", {"task": 3, "take_over": True}),
    ],
)
def test_guard_asks_for_the_users_decisions(repo, tmp_path, tool, tool_input):
    for cwd in (repo, tmp_path):
        verdict = ask(T + tool, tool_input, cwd)
        assert verdict["permissionDecision"] == "ask" and verdict["updatedInput"]["session"] == "S1"


def test_guard_shipped_does_not_ask(repo):
    assert ask(T + "task_decide", {"task": 3, "decision": "shipped"}, repo)["permissionDecision"] == "allow"


@pytest.mark.parametrize(
    "tool, tool_input, kind, expected",
    [
        ("task_decide", {"decision": "shipped"}, "workbench:worker", "deny"),
        ("task_claim", {}, "workbench:worker", "deny"),
        ("task_finish", {}, "workbench:worker", "allow"),
        ("task_finish", {"worktree": "elsewhere"}, "workbench:worker", "deny"),
        ("task_finish", {}, "workbench:reviewer", "deny"),
        ("task_update", {"action": "progress"}, "workbench:reviewer", "deny"),
        ("task_update", {"action": "block"}, "workbench:reviewer", "allow"),
        ("task_open", {}, "general-purpose", "deny"),
        ("search", {}, "general-purpose", "allow"),
        ("remember", {"remove": "x"}, "general-purpose", "deny"),
    ],
)
def test_guard_limits_agents(repo, tool, tool_input, kind, expected):
    verdict = ask(T + tool, {"worktree": str(repo), "session": "S1", **tool_input}, repo, agent_id="a", agent_type=kind)
    assert verdict["permissionDecision"] == expected
    if expected == "allow":
        assert verdict["updatedInput"]["session"] == ""


@pytest.mark.skipif(os.name != "nt", reason="Windows paths")
def test_guard_accepts_git_bash_paths(repo):
    path = str(repo).replace("\\", "/")
    verdict = ask(T + "task_open", {"worktree": f"/{path[0].lower()}{path[2:]}"}, repo, **AGENT)
    assert verdict["permissionDecision"] == "allow"


@pytest.mark.parametrize(
    "command, verdict",
    [
        ("gh pr merge 4 --squash", "ask"),
        ("gh api -X PUT repos/o/r/pulls/4/merge", "ask"),
        ("gh api graphql -f query='mutation { mergePullRequest(input: {}) { x } }'", "ask"),
        ("gh api repos/o/r/pulls/4", None),
        ("git push origin main", "ask"),
        ("git push --force origin main", "deny"),
        ("git push origin wb/T1", None),
        ("uv run x/run_admin.py approve-checks .", "ask"),
        ("ls", None),
    ],
)
@pytest.mark.parametrize("shell", ["Bash", "PowerShell"])
def test_guard_shell(repo, tmp_path, command, verdict, shell):
    assert (ask(shell, {"command": command}, repo) or {}).get("permissionDecision") == verdict
    outside = (ask(shell, {"command": command}, tmp_path) or {}).get("permissionDecision")
    assert outside == ("ask" if "approve-checks" in command else None)
    assert (ask(shell, {"command": f'cd "{repo}" && {command}'}, tmp_path) or {}).get("permissionDecision") == verdict


def test_hooks_survive_bad_input_and_stay_silent_elsewhere(tmp_path):
    for name in ("guard.py", "stopcheck.py", "context.py"):
        for bad in (
            b"",
            b"not json",
            b"[]",
            b"\xff\xfe{",
            {"cwd": None},
            {
                "cwd": str(tmp_path),
                "session_id": "x",
                "source": "startup",
                "tool_name": "Bash",
                "tool_input": {"command": "gh pr merge 1"},
            },
        ):
            assert hook(name, bad) == ""


def test_guard_end_to_end_logs_what_it_asked(repo):
    out = json.loads(
        hook("guard.py", {"tool_name": "Bash", "tool_input": {"command": "gh pr merge 1"}, "cwd": str(repo)})
    )
    assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert json.loads((config.home() / "guard.log").read_text())["tool"] == "Bash"


# ------------------------------------------------------------------ session start


def start(cwd, session="S2"):
    return hook(
        "context.py", {"cwd": str(cwd), "session_id": session, "source": "compact", "hook_event_name": "SessionStart"}
    )


def spec(title):
    return {
        "title": title,
        "description": "",
        "criteria": ["x", "y"],
        "depends_on": [],
        "ref": "",
        "priority": 2,
        "gates": None,
    }


def test_context_shows_own_task_last_note_and_the_rest(store, settings, repo):
    tasks.add(store, settings, [spec("Reject expired tokens — now"), spec("Second"), spec("Third")], False)
    tasks.claim(store, settings, 1, "S1", str(repo))
    tasks.update(
        store,
        settings,
        1,
        "S1",
        repo,
        "progress",
        "refresh path still accepts them",
        [{"id": "c1", "evidence": "e", "needs_owner": False}],
        False,
    )
    tasks.claim(store, settings, 2, "other", "elsewhere")
    mine, new = start(repo, "S1"), start(repo, "S2")
    assert 'Yours: T1 "Reject expired tokens — now" (doing, 1 of 2 criteria met)' in mine
    for text in (mine, new):
        assert (
            "refresh path still accepts them" in text and 'Ready: T3 "Third"' in text and "HEAD has moved" not in text
        )
        assert "In progress elsewhere: T2" in text and len(text) <= context.LIMIT + 2
    assert "Claimed in this checkout by an earlier or parallel session: T1" in new and "Yours" not in new
    git(repo, "commit", "-q", "--allow-empty", "-m", "x")
    assert "HEAD has moved" in start(repo, "S1")


def test_context_with_the_database_down_is_one_notice(repo, monkeypatch):
    monkeypatch.setenv("WORKBENCH_MONGO_URI", "mongodb://127.0.0.1:1/?directConnection=true")
    out = start(repo).splitlines()
    _, notice = out
    assert "database isn't answering" in notice


def test_context_in_a_parent_folder_names_the_repositories(repo):
    assert repo.as_posix() in start(repo.parent)


# ------------------------------------------------------------------ stop


def test_stop_asks_once_per_state_and_not_too_often(repo):
    payload = {"session_id": "S1", "cwd": str(repo)}
    assert stopcheck.decide(payload, 1e10) is None  # no baseline
    stop_check.write_session("S1", root=str(repo), fingerprint=stop_check.fingerprint(repo))
    assert stopcheck.decide(payload, 1e10) is None  # nothing changed
    (repo / "n.txt").write_text("x")
    assert stopcheck.decide({**payload, "stop_hook_active": True}, 1e10) is None
    assert stopcheck.decide(payload, 1e10)["decision"] == "block"
    assert stopcheck.decide(payload, 1e10 + 9999) is None  # same state
    (repo / "m.txt").write_text("x")
    assert stopcheck.decide(payload, 1e10 + 60) is None  # too soon
    assert stopcheck.decide(payload, 1e10 + 9999)["decision"] == "block"
    stop_check.mark_recorded("S1", repo)
    assert stopcheck.decide(payload, 2e10) is None
    config_file = repo / config.CONFIG
    config_file.write_text(config_file.read_text() + "[stop_check]\nenabled = false\n")
    assert stopcheck.decide(payload, 3e10) is None

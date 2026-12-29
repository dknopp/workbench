"""Every test runs against real MongoDB, in a throwaway database that is dropped afterwards. The server is
WORKBENCH_TEST_MONGO_URI, or the local container's (~/.claude/workbench/db.env). No test touches the real
`workbench` database, the real ~/.claude/workbench, or downloads a model."""

from __future__ import annotations

import os
import re
import secrets
import subprocess
from pathlib import Path

import pytest
from pymongo import MongoClient

from workbench import config, memory
from workbench.store import Store

ROOT = Path(__file__).resolve().parents[1]
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def _uri() -> str | None:
    if os.environ.get("WORKBENCH_TEST_MONGO_URI"):
        return os.environ["WORKBENCH_TEST_MONGO_URI"]
    path = Path.home() / ".claude" / "workbench" / "db.env"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    match = re.search(r"^WORKBENCH_MONGO_URI=(.+)$", text, re.M)
    return match.group(1).strip() if match else None


URI = _uri()


def pytest_configure(config):
    if not URI:
        raise pytest.UsageError("the tests need MongoDB: run /workbench:setup, or set WORKBENCH_TEST_MONGO_URI")
    try:
        with MongoClient(URI, serverSelectionTimeoutMS=5000) as client:
            client.admin.command("ping")
    except Exception as error:  # the URI holds a password: never print it
        raise pytest.UsageError(f"can't reach the test MongoDB ({type(error).__name__}); start its container") from None


@pytest.fixture(autouse=True)
def private_home(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("WORKBENCH_EMBEDDER", "hash")
    monkeypatch.setenv("WORKBENCH_DB_AUTOSTART", "0")
    memory._load.cache_clear()
    for name in [
        name for name in os.environ if name.startswith("GIT_")
    ]:  # set by git when a commit hook runs the tests
        monkeypatch.delenv(name)
    for key, value in GIT_ENV.items():
        monkeypatch.setenv(key, value)


@pytest.fixture
def dbname(monkeypatch):
    name = f"workbench_test_{secrets.token_hex(6)}"
    monkeypatch.setenv("WORKBENCH_MONGO_URI", URI)
    monkeypatch.setenv("WORKBENCH_MONGO_DB", name)
    yield name
    with MongoClient(URI) as client:
        client.drop_database(name)


@pytest.fixture
def store(dbname, monkeypatch):
    monkeypatch.setattr(
        Store, "_vector_index", lambda self, collection_name: True
    )  # slow to build; test_vector_indexes covers it
    opened = Store(URI, dbname)
    yield opened
    opened.client.close()


def git(cwd, *args) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


CONFIG = """[project]
repo = "me/demo"
[checks]
commands = ["git --version"]
"""


@pytest.fixture
def repo(tmp_path) -> Path:
    """A clone of a bare remote, set up for Workbench, with one commit on main."""
    remote, path = tmp_path / "remote.git", tmp_path / "demo"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(path))
    (path / config.CONFIG).write_text(CONFIG, encoding="utf-8")
    (path / "a.txt").write_text("one\n")
    commit(path, "init")
    git(path, "push", "-q", "origin", "HEAD:main")
    return path


@pytest.fixture
def settings(repo):
    return config.load(repo)


def commit(path: Path, message: str = "work") -> str:
    git(path, "add", "-A")
    git(path, "commit", "-qm", message)
    return git(path, "rev-parse", "HEAD")

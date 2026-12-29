"""The local MongoDB container, backups, and per-project setup. /workbench:setup runs this through src/run_admin.py.

The image (mongodb-atlas-local) bundles vector search. What was learned about running it:
* Podman on Windows: the default connection is often rootful, whose ports never reach 127.0.0.1. Prefer the rootless one.
* A fixed --hostname: the image stores its replica set under it, and a new one on existing volumes breaks MongoDB.
* Podman ignores the image's health check, so readiness is checked by connecting.

The connection string is saved in ~/.claude/workbench/db.env, never in a repository.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

from bson import json_util
from pymongo import MongoClient

from workbench import config, gitops
from workbench.config import CONFIG, DAY, home
from workbench.exceptions import WorkbenchError
from workbench.store import COLLECTIONS, Store, mongo_uri, open_store, read_env

IMAGE = os.environ.get("WORKBENCH_DB_IMAGE", "docker.io/mongodb/mongodb-atlas-local:9.0.4")
PORT = int(os.environ.get("WORKBENCH_DB_PORT", "27028"))
OWN = "workbench-db"
KEEP_BACKUPS = 7
SEARCH_START_SECONDS = 60


def runtime() -> list[str]:
    """The container CLI, with the connection to use (rootless Podman when available)."""
    if shutil.which("podman"):
        names = subprocess.run(
            ["podman", "system", "connection", "list", "--format", "{{.Name}}"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.split()
        rootless = [n for n in names if f"{n}-root" in names]
        return ["podman", *(["--connection", rootless[0]] if rootless else [])]
    if shutil.which("docker"):
        return ["docker"]
    raise WorkbenchError("the database runs in a container: install Podman (or Docker) first")


def _call(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*runtime(), *args],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
    )


def _run(args: list[str]) -> str:
    result = _call(args)
    if result.returncode != 0:
        raise WorkbenchError(f"`{' '.join(args[:2])}` failed: {(result.stderr or result.stdout).strip()[-800:]}")
    return result.stdout.strip()


def ensure_runtime() -> None:
    """Make sure the runtime answers, so an unreachable one is never mistaken for a missing container. Podman's VM
    stops when the computer restarts; start it again."""
    if _call(["ps", "-q"]).returncode == 0:
        return
    if runtime()[0] == "podman":
        subprocess.run(
            ["podman", "machine", "start"], capture_output=True, timeout=300, stdin=subprocess.DEVNULL, check=False
        )
    result = _call(["ps", "-q"])
    if result.returncode != 0:
        raise WorkbenchError(
            f"can't reach {runtime()[0]} ({(result.stderr or result.stdout).strip()[-300:]}). Start it, then retry."
        )


def _state(name: str) -> str | None:
    result = _call(["inspect", "-f", "{{.State.Status}}", name])
    if result.returncode == 0:
        return result.stdout.strip()
    if re.search("no such|not found", result.stderr or "", re.I):
        return None
    raise WorkbenchError(f"couldn't inspect container {name}: {(result.stderr or result.stdout).strip()[-300:]}")


def _save_env(uri: str, container: str) -> None:
    home().mkdir(parents=True, exist_ok=True)
    path = home() / "db.env"
    path.write_text(f"WORKBENCH_MONGO_URI={uri}\nWORKBENCH_DB_CONTAINER={container}\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        path.chmod(0o600)


def _wait(uri: str, timeout: float = 180) -> None:
    deadline, last = time.time() + timeout, ""
    while time.time() < deadline:
        try:
            with MongoClient(uri, serverSelectionTimeoutMS=2000) as client:
                client.admin.command("ping")
            return
        except Exception as error:  # not up yet
            last = type(error).__name__
            time.sleep(1)
    raise WorkbenchError(f"the database didn't become ready in {timeout:.0f} s ({last})")


def start() -> dict:
    """Start the database, creating it the first time, and wait until it answers."""
    if os.environ.get("WORKBENCH_MONGO_URI"):
        _wait(os.environ["WORKBENCH_MONGO_URI"], 20)
        return {"using": "WORKBENCH_MONGO_URI"}
    ensure_runtime()
    name = read_env().get("WORKBENCH_DB_CONTAINER", OWN)
    state = _state(name)
    if state is None:
        # Reuse a saved password: the volumes may outlive the container, and MongoDB only sets it on an empty one
        match = re.search(r"//workbench:([^@/]+)@", mongo_uri() or "")
        if name != OWN:
            raise WorkbenchError(
                f"container {name} is gone. Remove {(home() / 'db.env').as_posix()} to create a new database."
            )
        password = match.group(1) if match else secrets.token_urlsafe(18)
        _save_env(f"mongodb://workbench:{password}@127.0.0.1:{PORT}/?directConnection=true", OWN)
        _run(
            [
                "run",
                "-d",
                "--name",
                OWN,
                "--hostname",
                OWN,
                "--restart",
                "unless-stopped",
                "-p",
                f"127.0.0.1:{PORT}:27017",
                "-e",
                "MONGODB_INITDB_ROOT_USERNAME=workbench",
                "-e",
                f"MONGODB_INITDB_ROOT_PASSWORD={password}",
                "-v",
                f"{OWN}-data:/data/db",
                "-v",
                f"{OWN}-config:/data/configdb",
                "-v",
                f"{OWN}-mongot:/data/mongot",
                IMAGE,
            ]
        )
    elif state != "running":
        _run(["start", name])
    _wait(mongo_uri())
    store, deadline = open_store(autostart=False), time.time() + SEARCH_START_SECONDS
    store.collection("tasks")  # creates the indexes
    while not store.ensure_vector_indexes() and time.time() < deadline:  # the search service starts after the database
        time.sleep(1)
    return {"container": name, "was": state or "created"}


def autostart() -> bool:
    """Start the database for a server that can't reach it. False when it isn't ours to start."""
    if os.environ.get("WORKBENCH_MONGO_URI") or os.environ.get("WORKBENCH_DB_AUTOSTART") == "0" or not read_env():
        return False
    start()
    return True


def down() -> dict:
    """Stop the database container. Data stays in its volumes."""
    name = read_env().get("WORKBENCH_DB_CONTAINER", OWN)
    _run(["stop", name])
    return {"container": name, "status": "stopped; its data is kept"}


def status() -> dict:
    """Where the database is and how many documents it holds."""
    store = open_store(autostart=False)
    return {
        "ok": True,
        "container": read_env().get("WORKBENCH_DB_CONTAINER"),
        "database": store.db.name,
        "version": store.client.server_info()["version"],
        "documents": {c: store.collection(c).estimated_document_count() for c in COLLECTIONS},
    }


# --------------------------------------------------------------------------- backups


def backups() -> list[Path]:
    """The backup files, oldest first."""
    return sorted((home() / "backups").glob("workbench-*.jsonl.gz"))


def backup(store: Store | None = None) -> dict:
    """Every collection as gzipped lines of MongoDB's extended JSON. Keeps the latest seven."""
    store = store or open_store()
    out = home() / "backups" / time.strftime("workbench-%Y%m%d-%H%M%S.jsonl.gz")
    out.parent.mkdir(parents=True, exist_ok=True)
    counts, partial = dict.fromkeys(COLLECTIONS, 0), out.with_suffix(f".{os.getpid()}.part")
    with gzip.open(partial, "wt", encoding="utf-8") as stream:
        stream.write(json.dumps({"workbench_backup": 1, "at": time.time()}) + "\n")
        for collection_name in COLLECTIONS:
            for doc in store.collection(collection_name).find({}):
                stream.write(json_util.dumps({"c": collection_name, "d": doc}) + "\n")
                counts[collection_name] += 1
    partial.replace(out)
    for old in backups()[:-KEEP_BACKUPS]:
        old.unlink(missing_ok=True)
    return {"file": out.as_posix(), "documents": counts}


def backup_if_due(store: Store) -> None:
    """Back up when the newest backup is more than a day old."""
    last = backups()
    if not last or time.time() - last[-1].stat().st_mtime > DAY:
        backup(store)


def restore(path: str, store: Store | None = None) -> dict:
    """Load a backup. Documents with the same id are replaced and others left alone, so this merges, never wipes."""
    store, counts = store or open_store(), dict.fromkeys(COLLECTIONS, 0)
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        if json.loads(stream.readline() or "{}").get("workbench_backup") != 1:
            raise WorkbenchError(f"{path} isn't a Workbench backup")
        for line in stream:
            record = json_util.loads(line)
            store.collection(record["c"]).replace_one({"_id": record["d"]["_id"]}, record["d"], upsert=True)
            counts[record["c"]] += 1
    return {"restored": counts}


# --------------------------------------------------------------------------- per project

TEMPLATE = """\
# Workbench settings for this repository. Commit this file, or add it to .gitignore.
[project]
repo = {repo}
base_branch = {base}

[checks]            # run by task_verify. After a change, /workbench:setup asks you to approve them again.
commands = {commands}
timeout_minutes = 20
"""


def init(cwd: Path, commands: list[str]) -> dict:
    """Write a repository's settings file and register the project."""
    root = gitops.main_root(cwd)
    if (root / CONFIG).exists():
        raise WorkbenchError(f"{(root / CONFIG).as_posix()} already exists; edit it instead")
    url = gitops.run(root, "remote", "get-url", "origin").stdout.strip()
    match = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$", url)
    ref = gitops.run(root, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD").stdout.strip()
    repo, base = (
        match.group(1) if match else f"local/{root.name}",
        ref.removeprefix("origin/") or gitops.branch(root) or "main",
    )
    text = TEMPLATE.format(
        repo=json.dumps(repo), base=json.dumps(base), commands=json.dumps(commands, ensure_ascii=False)
    )
    (root / CONFIG).write_text(text, encoding="utf-8", newline="\n")
    open_store().set_project(repo, base_branch=base)
    return {"wrote": (root / CONFIG).as_posix(), "project": repo, "base_branch": base}


def approve_checks(cwd: Path) -> dict:
    """Record that the user approves the check commands as they are now."""
    settings = config.load(gitops.main_root(cwd))
    open_store().set_project(
        settings.project, checks={"commands": settings.checks, "hash": settings.checks_hash, "approved_at": time.time()}
    )
    return {"approved": settings.checks}


def main() -> None:
    """The command line of run_admin.py."""
    parser = argparse.ArgumentParser(prog="workbench-admin")
    commands = ["up", "down", "status", "backup", "restore", "init", "approve-checks"]
    parser.add_argument("command", choices=commands)
    parser.add_argument("path", nargs="?", default=".", help="the repository, or the backup to restore")
    parser.add_argument("--check", action="append", default=[], help="init: a check command (repeatable)")
    options = parser.parse_args()
    where = Path(config.native(options.path))
    todo = {
        "up": start,
        "down": down,
        "status": status,
        "backup": backup,
        "restore": lambda: restore(str(where)),
        "init": lambda: init(where, options.check),
        "approve-checks": lambda: approve_checks(where),
    }
    try:
        print(json.dumps(todo[options.command](), indent=1))  # noqa: T201 - a command-line tool's output
    except WorkbenchError as error:
        sys.exit(f"workbench: {error}")

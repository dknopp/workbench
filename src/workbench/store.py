"""The MongoDB connection, its indexes, and the queries that lessons and notes share. Everything is keyed by project
(`owner/name`), so one database serves every repository. The task rules are in workbench.tasks."""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import secrets
import threading
import time
from collections.abc import Callable
from typing import Any

from pymongo import ASCENDING, MongoClient
from pymongo.collection import Collection
from pymongo.errors import ConnectionFailure
from pymongo.operations import SearchIndexModel

from workbench.config import DAY, home
from workbench.exceptions import WorkbenchError

SCHEMA_VERSION = 2
VECTOR_DIM = 384
VECTOR_INDEXES = {
    "memories": ("memory_vec", ("project", "shared", "model", "kind")),
    "notes": ("notes_vec", ("project", "model", "kind")),
}
COLLECTIONS = ("projects", "tasks", "notes", "memories", "runs", "events")
EVENT_DAYS = 180


class Store:
    """The database, set up at first use. Safe to share between threads."""

    def __init__(self, uri: str, db: str, autostart: Callable[[], bool] | None = None, timeout_ms: int = 4000) -> None:
        self.client = MongoClient(uri, serverSelectionTimeoutMS=timeout_ms, connectTimeoutMS=timeout_ms, tz_aware=False)
        self.db = self.client[db]
        self._ready = False
        self._autostart = autostart  # start the local container when it's down; may be called again later
        self._lock = threading.Lock()

    def collection(self, name: str) -> Collection:
        """A collection, after making sure that the indexes exist."""
        if not self._ready:
            with self._lock:
                if not self._ready:
                    self._setup()
                    self._ready = True
        return self.db[name]

    def restart(self) -> bool:
        """The database went away: start the local container. False when it isn't ours to start."""
        with self._lock:
            return bool(self._autostart and self._autostart())

    def _setup(self) -> None:
        try:
            meta = self.db.meta.find_one({"_id": "schema"})
        except ConnectionFailure as error:
            if not (self._autostart and self._autostart()):
                raise WorkbenchError(
                    f"can't reach the database ({type(error).__name__}). /workbench:setup starts it."
                ) from error
            meta = self.db.meta.find_one({"_id": "schema"})
        if (meta or {}).get("version", 0) >= SCHEMA_VERSION:
            return
        self.db.tasks.create_index(
            [("project", ASCENDING), ("status", ASCENDING), ("priority", ASCENDING), ("number", ASCENDING)]
        )
        self.db.tasks.create_index(
            [("project", ASCENDING), ("tracker.vendor", ASCENDING), ("tracker.key", ASCENDING)],
            unique=True,
            partialFilterExpression={"tracker.key": {"$exists": True}},
        )
        self.db.tasks.create_index(  # a run's worker slot is used once: see tasks/runs.py
            "claim.slot", unique=True, partialFilterExpression={"claim.slot": {"$exists": True}}
        )
        self.db.runs.create_index("project", unique=True, partialFilterExpression={"active": True})
        self.db.notes.create_index([("project", ASCENDING), ("task", ASCENDING), ("at", ASCENDING)])
        self.db.memories.create_index([("project", ASCENDING), ("shared", ASCENDING)])
        self.db.events.create_index([("project", ASCENDING), ("run", ASCENDING), ("at", ASCENDING)])
        self.db.events.create_index("expires", expireAfterSeconds=0)
        if self.ensure_vector_indexes():  # otherwise the next process tries again
            self.db.meta.update_one({"_id": "schema"}, {"$set": {"version": SCHEMA_VERSION}}, upsert=True)

    def ensure_vector_indexes(self) -> bool:
        """Create the vector indexes that are missing. False when the server's search service can't yet, or at all."""
        exist = [self._vector_index(collection_name) for collection_name in VECTOR_INDEXES]
        return all(exist)

    def _vector_index(self, collection_name: str) -> bool:
        """Built in the background by the server. Without one, search falls back to exact cosine in Python."""
        name, filters = VECTOR_INDEXES[collection_name]
        definition = {
            "fields": [
                {"type": "vector", "path": "vec", "numDimensions": VECTOR_DIM, "similarity": "cosine"},
                *({"type": "filter", "path": f} for f in filters),
            ]
        }
        with contextlib.suppress(Exception):
            if collection_name not in self.db.list_collection_names():
                self.db.create_collection(collection_name)
            if not any(i.get("name") == name for i in self.db[collection_name].list_search_indexes()):
                self.db[collection_name].create_search_index(
                    SearchIndexModel(name=name, type="vectorSearch", definition=definition)
                )
            return True
        return False

    # ------------------------------------------------------------------ projects and events

    def project(self, project: str) -> dict:
        """A project's document, or {}."""
        return self.collection("projects").find_one({"_id": project}) or {}

    def set_project(self, project: str, **fields: Any) -> None:
        """Set fields of a project, creating it if needed."""
        self.collection("projects").update_one(
            {"_id": project}, {"$set": fields, "$setOnInsert": {"created": time.time()}}, upsert=True
        )

    def next_numbers(self, project: str, count: int) -> range:
        """Reserve task numbers. Parallel callers never get the same ones."""
        doc = self.collection("projects").find_one_and_update(
            {"_id": project}, {"$inc": {"last_task": count}}, upsert=True, return_document=True
        )
        return range(doc["last_task"] - count + 1, doc["last_task"] + 1)

    def next_run(self, project: str) -> int:
        """Reserve a number for a run."""
        doc = self.collection("projects").find_one_and_update(
            {"_id": project}, {"$inc": {"last_run": 1}}, upsert=True, return_document=True
        )
        return doc["last_run"]

    def event(self, project: str, event: str, task: int | None = None, run: str | None = None, **details: Any) -> None:
        """Record what happened, for later statistics. Events expire."""
        now = time.time()
        expires = dt.datetime.fromtimestamp(now + EVENT_DAYS * DAY, dt.UTC).replace(tzinfo=None)
        self.collection("events").insert_one(
            {"project": project, "run": run, "task": task, "event": event, "at": now, **details, "expires": expires}
        )

    # ------------------------------------------------------------------ notes and lessons

    def add_note(  # noqa: PLR0913, PLR0917
        self,
        project: str,
        task: int,
        kind: str,
        text: str,
        vector: list[float] | None = None,
        model: str | None = None,
        **details: Any,
    ) -> None:
        """Save a note on a task."""
        self.collection("notes").insert_one(
            {
                "_id": secrets.token_hex(8),
                "project": project,
                "task": task,
                "kind": kind,
                "text": text,
                "vec": vector,
                "model": model,
                "at": time.time(),
                **details,
            }
        )

    def notes(self, project: str, task: int, limit: int, kinds: tuple[str, ...] = ()) -> list[dict]:
        """The latest notes, newest first. The `task` kind is the description, kept only so search can find it."""
        query = {"project": project, "task": task, "kind": {"$in": list(kinds)} if kinds else {"$ne": "task"}}
        return list(self.collection("notes").find(query, {"vec": 0}).sort("at", -1).limit(limit))

    def add_memory(self, project: str, doc: dict) -> None:
        """Save a lesson."""
        self.collection("memories").replace_one({"_id": doc["_id"]}, {**doc, "project": project}, upsert=True)

    def update_memory(
        self, project: str, lesson_id: str, fields: dict | None = None, increments: dict | None = None
    ) -> None:
        """Set or increase fields of a lesson."""
        change = {**({"$set": fields} if fields else {}), **({"$inc": increments} if increments else {})}
        if change:
            self.collection("memories").update_one({"_id": lesson_id, "project": project}, change)

    def delete_memory(self, project: str, lesson_id: str) -> bool:
        """Delete a lesson. False when the project has none with that id."""
        return self.collection("memories").delete_one({"_id": lesson_id, "project": project}).deleted_count > 0

    @staticmethod
    def _scope(project: str, include_shared: bool) -> dict:
        return {"$or": [{"project": project}, {"shared": True}]} if include_shared else {"project": project}

    def memories(self, project: str, include_shared: bool = False) -> list[dict]:
        """A project's lessons, with those other projects share if asked."""
        return list(self.collection("memories").find(self._scope(project, include_shared)))

    def vector_search(  # noqa: PLR0913, PLR0917
        self,
        project: str,
        vector: list[float],
        model: str,
        limit: int,
        include_shared: bool = False,
        kind: str | None = None,
        collection_name: str = "memories",
    ) -> list[tuple[dict, float]]:
        """[(document, cosine)], best first. NotImplementedError when there's no usable index (also while it is still
        being built and returns nothing), so the caller compares directly."""
        conditions = {"$and": [{"model": model}, self._scope(project, include_shared)]}
        if kind:
            conditions["$and"].append({"kind": "harness"} if kind == "harness" else {"kind": {"$ne": "harness"}})
        try:
            docs = list(
                self.collection(collection_name).aggregate(
                    [
                        {
                            "$vectorSearch": {
                                "index": VECTOR_INDEXES[collection_name][0],
                                "path": "vec",
                                "queryVector": vector,
                                "filter": conditions,
                                "numCandidates": max(50, limit * 20),
                                "limit": limit,
                            }
                        },
                        {"$addFields": {"_score": {"$meta": "vectorSearchScore"}}},
                    ]
                )
            )
        except Exception as error:
            raise NotImplementedError(f"vector search unavailable: {type(error).__name__}") from error
        if not docs and self.collection(collection_name).count_documents(conditions, limit=1):
            raise NotImplementedError("vector index not ready yet")
        # MongoDB reports cosine as (1 + cos) / 2; return plain cosine, like the fallback
        return [(d, 2 * d.pop("_score") - 1) for d in docs]


# --------------------------------------------------------------------------- opening it


def read_env() -> dict[str, str]:
    """~/.claude/workbench/db.env: the connection string and the container's name."""
    try:
        lines = (home() / "db.env").read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line)


def mongo_uri() -> str | None:
    """The connection string, from the environment or the saved file."""
    return os.environ.get("WORKBENCH_MONGO_URI") or read_env().get("WORKBENCH_MONGO_URI")


def open_store(timeout_ms: int = 4000, autostart: bool = True) -> Store:
    """Connect with the saved settings. The connection itself is made at first use."""
    uri = mongo_uri()
    if not uri:
        raise WorkbenchError("Workbench's database isn't set up. The user can run /workbench:setup.")

    def start() -> bool:
        from workbench import db  # noqa: PLC0415 - db imports this module

        return db.autostart()

    return Store(uri, os.environ.get("WORKBENCH_MONGO_DB", "workbench"), start if autostart else None, timeout_ms)

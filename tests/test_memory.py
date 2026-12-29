from __future__ import annotations

import time

import pytest
from conftest import URI

from workbench import db, memory, tasks, views
from workbench.exceptions import WorkbenchError
from workbench.store import SCHEMA_VERSION, Store

P, Q = "me/demo", "me/other"
CSV = "CSV export: write the file with newline='' or Windows adds blank rows between lines."
TASK = {
    "title": "CSV export",
    "description": "of the report",
    "criteria": ["x"],
    "depends_on": [],
    "ref": "",
    "priority": 2,
    "gates": None,
}


def test_near_duplicates_merge_within_a_kind(store):
    first = memory.remember(store, P, [CSV])[0]
    again = memory.remember(store, P, ["- " + CSV + " "])[0]
    assert again["merged"] and again["id"] == first["id"]
    assert not memory.remember(store, P, [CSV], memory.LessonOptions(kind="harness"))[0]["merged"]
    assert {m["kind"]: m["uses"] for m in store.memories(P)} == {"code": 2, "harness": 1}


def test_search_scope_and_sharing(store):
    memory.remember(store, P, [CSV])
    memory.remember(
        store, Q, ["CSV export of invoices: quote every field in the CSV file."], memory.LessonOptions(shared=True)
    )
    memory.remember(store, Q, ["CSV export of the private report uses a CSV file too."])
    assert {m["project"] for m, _ in memory.search(store, P, "CSV export file")} == {P}
    shared = memory.search(store, P, "CSV export file", share=True)
    assert sorted(lesson["project"] for lesson, _ in shared) == sorted([P, Q])


def test_cap_drops_the_least_used(store):
    for index, words in enumerate(["alpha bravo charlie", "delta echo foxtrot", "golf hotel india"]):
        memory.remember(store, P, [words] * (1 if index else 2), memory.LessonOptions(cap=2))
    kept, other = [m["text"] for m in store.memories(P)]
    assert "alpha" in kept + other


def test_recall_labels_and_counts(store):
    memory.remember(store, P, [CSV], memory.LessonOptions(task=4))
    out = memory.recall(store, P, "CSV export file")
    assert memory.RECALL_HEADING in out and "me/demo T4" in out
    assert store.memories(P)[0]["recalled"] == 1


def test_without_the_model_notes_are_kept_and_found_later(store, settings, monkeypatch):
    def fail(self):
        raise OSError("offline")

    task = tasks.get(store, P, tasks.add(store, settings, [TASK], False)[0]["number"])
    monkeypatch.setattr(memory.FastEmbedder, "__init__", fail)
    monkeypatch.setenv("WORKBENCH_EMBEDDER", "fastembed")
    memory._load.cache_clear()
    tasks.add_note(store, P, 1, "progress", "blank rows come from the CSV export")
    assert "embedding model can't load" in views.brief(store, settings, task)
    for use in (lambda: memory.remember(store, P, [CSV]), lambda: memory.search_notes(store, P, "CSV export")):
        with pytest.raises(WorkbenchError, match="embedding model can't load"):
            use()
    monkeypatch.setenv("WORKBENCH_EMBEDDER", "hash")
    assert "blank rows" in memory.search_notes(store, P, "blank rows CSV export")[0][0]["text"]


def test_notes_never_become_lessons(store, settings):
    tasks.add(
        store,
        settings,
        [TASK],
        False,
    )
    assert memory.search(store, P, "CSV export of the report") == []
    assert memory.search_notes(store, P, "CSV export of the report")[0][0]["task"] == 1


def test_backup_restores_into_an_empty_database(store, settings, dbname, monkeypatch):
    tasks.add(
        store,
        settings,
        [
            {
                "title": "One",
                "description": "",
                "criteria": ["x"],
                "depends_on": [],
                "ref": "",
                "priority": 2,
                "gates": None,
            }
        ],
        False,
    )
    tasks.claim(store, settings, 1, "A", "")
    memory.remember(store, P, [CSV])

    def dump():
        return {c: sorted(map(repr, store.collection(c).find({}))) for c in db.COLLECTIONS}

    before, made = dump(), db.backup(store)
    assert made["documents"] == {"projects": 1, "tasks": 1, "notes": 1, "memories": 1, "runs": 0, "events": 2}
    store.client.drop_database(dbname)
    fresh = Store(URI, dbname)
    assert fresh.collection("tasks").count_documents({}) == 0
    db.restore(made["file"], fresh)
    assert dump() == before
    [added] = tasks.add(
        fresh,
        settings,
        [
            {
                "title": "Two",
                "description": "",
                "criteria": ["x"],
                "depends_on": ["T1"],
                "ref": "",
                "priority": 2,
                "gates": None,
            }
        ],
        False,
    )
    assert added["depends_on"] == [1] and added["_id"].endswith("#T2")


def test_keeps_seven_backups_and_one_a_day(store):
    folder, old = db.home() / "backups", 9
    folder.mkdir(parents=True)
    for index in range(old):
        (folder / f"workbench-20200101-00000{index}.jsonl.gz").write_bytes(b"")
    db.backup_if_due(store)  # the newest is minutes old
    assert len(db.backups()) == old
    db.backup(store)
    assert len(db.backups()) == db.KEEP_BACKUPS


@pytest.mark.vector
def test_vector_indexes(dbname):
    """The real $vectorSearch indexes, for lessons and notes. Opt in with -m vector: building them takes a while."""
    store = Store(URI, dbname)
    memory.remember(store, P, [CSV, "Login page: the session cookie must be HttpOnly."])
    memory.remember(store, Q, ["CSV export of invoices: quote every field in the CSV file."])
    vector, model = memory.embed_one(CSV)
    store.add_note(P, 1, "progress", CSV, vector, model)
    for collection_name, want in (("memories", 2), ("notes", 1)):
        deadline = time.time() + 120
        while True:
            try:
                if len(hits := store.vector_search(P, vector, model, 10, collection_name=collection_name)) == want:
                    break
            except NotImplementedError:
                hits = None
            assert time.time() < deadline, f"{collection_name}: {hits}"
            time.sleep(1)
        assert hits[0][0]["text"] == CSV and hits[0][1] == pytest.approx(1, abs=1e-3)
        assert all(d["project"] == P for d, _ in hits)


def test_setup_is_tried_again_until_the_vector_indexes_exist(dbname, monkeypatch):
    for created, version in ((False, None), (True, {"_id": "schema", "version": SCHEMA_VERSION})):
        monkeypatch.setattr(Store, "_vector_index", lambda self, collection_name, created=created: created)
        store = Store(URI, dbname)
        store.collection("tasks")
        assert store.db.meta.find_one({"_id": "schema"}) == version

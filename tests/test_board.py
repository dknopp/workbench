"""A run's tasks as cards for a task board."""

from __future__ import annotations

import time

import pytest
from test_runs import fill
from test_tasks import P, add, approve_checks, force, spec

from workbench import board, tasks


@pytest.fixture
def run(store, settings):
    approve_checks(store, settings)
    return tasks.begin(store, settings, "S1", 2, 1)["name"]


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


def test_plans_to_approve_come_first_and_stay_there(store, settings):
    approve_checks(store, settings)
    add(store, settings, spec("One"), spec("Two"), spec("Risky", gates={"approval": True}), unattended=True)
    active = tasks.begin(store, settings, "S1", 2, 1)
    add(store, settings, spec("Risky, but new", gates={"approval": True}), unattended=True)
    order = ["T3", "T1", "T2", "T4"]
    assert [card["key"] for card in board.cards(store, active)] == order
    for number, status in ((1, "ship"), (2, "blocked"), (3, "approval"), (4, "approval")):
        force(store, number, status=status)
        assert [card["key"] for card in board.cards(store, active)] == order

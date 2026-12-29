"""Creating tasks."""

from __future__ import annotations

import time

from workbench.config import Config
from workbench.exceptions import WorkbenchError
from workbench.store import Store
from workbench.tasks.common import add_note, parse


def add(store: Store, settings: Config, specs: list[dict], unattended: bool) -> list[dict]:
    """Create tasks together. `depends_on` takes existing tasks ("T9") and the `ref` of others in the same call."""
    problems, refs = [], [spec["ref"] for spec in specs if spec.get("ref")]
    if len(set(refs)) != len(refs):
        problems.append("two tasks share a ref")
    existing = {t["number"] for t in store.collection("tasks").find({"project": settings.project}, {"number": 1})}
    for spec in specs:
        if not spec["title"].strip():
            problems.append("a task has no title")
        if not [c for c in spec["criteria"] if c.strip()]:
            problems.append(f"{spec['title']!r} has no acceptance criteria")
        for wanted in spec["depends_on"]:
            if wanted not in refs and not (wanted.upper().removeprefix("T").isdigit() and parse(wanted) in existing):
                problems.append(
                    f"{spec['title']!r} depends on {wanted!r}, which is neither a task nor a ref in this call"
                )
    # A cycle can only be among the new tasks: remove those whose dependencies are settled until none is left
    left = {spec["ref"]: set(spec["depends_on"]) & set(refs) for spec in specs if spec.get("ref")}
    while free := [ref for ref, dependencies in left.items() if not dependencies & left.keys()]:
        for ref in free:
            del left[ref]
    if left:
        problems.append("these depend on each other in a circle: " + ", ".join(sorted(left)))
    if problems or not specs:
        raise WorkbenchError("; ".join(problems) or "no tasks given")

    numbers = store.next_numbers(settings.project, len(specs))
    by_ref = {spec["ref"]: number for spec, number in zip(specs, numbers, strict=True) if spec.get("ref")}
    now, docs = time.time(), []
    for spec, number in zip(specs, numbers, strict=True):
        gates = {
            **(settings.gates if unattended else {"approval": False, "review": False, "ship": False}),
            **(spec["gates"] or {}),
        }
        docs.append(
            {
                "_id": f"{settings.project}#T{number}",
                "project": settings.project,
                "number": number,
                "title": " ".join(spec["title"].split()),
                "description": spec["description"].strip(),
                "status": "todo",
                "priority": spec["priority"],
                "criteria": [
                    {"id": f"c{i}", "text": c.strip(), "met": False, "evidence": None}
                    for i, c in enumerate((c for c in spec["criteria"] if c.strip()), 1)
                ],
                "depends_on": sorted({by_ref.get(wanted) or parse(wanted) for wanted in spec["depends_on"]}),
                "gates": gates,
                "model": spec.get("model"),
                "plan": {"text": None, "approved_at": None, "approved_rev": None, "rev": 0},
                "claim": None,
                "branch": f"wb/T{number}",
                "commit": None,
                "pr_url": None,
                "checks": None,
                "review": {"rounds": 0, "last": None},
                "blocked_reason": None,
                "rev": 1,
                "synced_rev": 0,
                "created": now,
                "updated": now,
            }
        )
    store.collection("tasks").insert_many(docs)
    for doc in docs:
        store.event(settings.project, "added", doc["number"])
        add_note(store, settings.project, doc["number"], "task", f"{doc['title']}\n{doc['description']}")
    return docs

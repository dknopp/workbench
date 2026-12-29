"""Tasks: the allowed moves, claims and finish rules. Every rule about a task's state is in this package.

A claim lives on its task, so taking one is a single conditional update: of two callers, one wins. An expired claim
still belongs to its holder until someone else takes the task, because agents can start late.
"""

from workbench.tasks.check import Submission, verify
from workbench.tasks.common import add_note, expired, get, move, parse, touch
from workbench.tasks.constants import DECISIONS, MOVES, NEEDS_TEXT, OPEN
from workbench.tasks.create import add
from workbench.tasks.modify import claim, decide, finish, link, update
from workbench.tasks.read import listing, ready, ready_after, unfinished

__all__ = [
    "DECISIONS",
    "MOVES",
    "NEEDS_TEXT",
    "OPEN",
    "Submission",
    "add",
    "add_note",
    "claim",
    "decide",
    "expired",
    "finish",
    "get",
    "link",
    "listing",
    "move",
    "parse",
    "ready",
    "ready_after",
    "touch",
    "unfinished",
    "update",
    "verify",
]

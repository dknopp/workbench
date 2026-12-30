"""Tasks: the allowed moves, claims and finish rules. Every rule about a task's state is in this package.

A claim lives on its task, so taking one is a single conditional update: of two callers, one wins. An expired claim
still belongs to its holder until someone else takes the task, because agents can start late.
"""

from workbench.tasks.check import Submission, checks_problem, verify
from workbench.tasks.common import add_note, expired, get, move, parse, touch
from workbench.tasks.constants import DECISIONS, MOVES, NEEDS_TEXT, OPEN
from workbench.tasks.create import add
from workbench.tasks.features import base_of, landed, only_landing_left, outside
from workbench.tasks.jobs import Agent, open_job
from workbench.tasks.modify import claim, decide, finish, link, update
from workbench.tasks.read import listing, ready, ready_after, unfinished
from workbench.tasks.review import Review, review
from workbench.tasks.runs import begin, check_size, close_earlier, end, fill, find, record_usage, status, wrap

__all__ = [
    "DECISIONS",
    "MOVES",
    "NEEDS_TEXT",
    "OPEN",
    "Agent",
    "Review",
    "Submission",
    "add",
    "add_note",
    "base_of",
    "begin",
    "check_size",
    "checks_problem",
    "claim",
    "close_earlier",
    "decide",
    "end",
    "expired",
    "fill",
    "find",
    "finish",
    "landed",
    "only_landing_left",
    "outside",
    "get",
    "link",
    "listing",
    "move",
    "open_job",
    "parse",
    "ready",
    "ready_after",
    "record_usage",
    "review",
    "status",
    "touch",
    "unfinished",
    "update",
    "verify",
    "wrap",
]

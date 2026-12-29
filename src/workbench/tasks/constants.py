"""The states a task can be in, the allowed moves between them, and size limits."""

OPEN = ("todo", "doing", "approval", "review", "ship", "blocked")
MOVES = {
    ("todo", "doing"),
    ("doing", "approval"),
    ("approval", "todo"),
    ("doing", "review"),
    ("doing", "ship"),
    ("doing", "done"),
    ("review", "ship"),
    ("review", "done"),
    ("review", "todo"),
    ("review", "blocked"),
    ("ship", "done"),
    ("ship", "todo"),
    ("doing", "blocked"),
    ("doing", "todo"),
    ("blocked", "todo"),
    *((s, "dropped") for s in OPEN),
}
DECISIONS = {
    "approve": ("approval", "todo"),
    "reject": ("approval", "todo"),
    "shipped": ("ship", "done"),
    "send_back": ("ship", "todo"),
    "unblock": ("blocked", "todo"),
    "drop": (None, "dropped"),
}
NEEDS_TEXT = {"reject", "send_back"}
MAX_NOTE, MAX_PLAN = 4000, 20000  # characters

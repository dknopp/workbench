"""Which branches the `git push` commands in a piece of shell text would change. For the guard hook: it reads text, so it
is a safety net and can be fooled. Standard library only."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

TOKEN = r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s;&|()<>'"])+"""
GIT = rf"\bgit(?:\.exe)?(?P<options>(?:[ \t]+-[cC][ \t]+{TOKEN}|[ \t]+--?[\w-]+(?:={TOKEN})?)*)[ \t]+"
PUSH = re.compile(rf"{GIT}push\b(?P<words>(?:[ \t]+{TOKEN})*)")
SWITCH = re.compile(rf"{GIT}(?:checkout|switch)\b(?P<words>(?:[ \t]+{TOKEN})*)")
FOLDER = re.compile(rf"-C[ \t]+({TOKEN})")
TAKES_VALUE = {"-o", "--push-option", "--receive-pack", "--exec", "--repo"}
NEW_BRANCH = {"-b", "-B", "-c", "-C", "--create", "--force-create", "--orphan"}
EVERY_BRANCH = {"--all", "--branches", "--mirror"}


@dataclass(frozen=True)
class Push:
    """One `git push`."""

    folder: str  # from `git -C`, or ""
    branches: frozenset[str]  # what it names; "" is the branch that is checked out now
    everything: bool
    force: bool


def _words(text: str) -> list[str]:
    return [re.sub("[\"']", "", word) for word in re.findall(TOKEN, text)]


def _checked_out(command: str) -> set[str]:
    """What may be checked out after this much of the command. "" is what is checked out now: it stays possible unless a
    new branch was made, because `git checkout x` may also restore a file."""
    possible = {""}
    for match in SWITCH.finditer(command):
        words = _words(match["words"])
        names = [word for word in words if not word.startswith("-")]
        if names:
            possible = {names[0]} if NEW_BRANCH & set(words) else possible | {names[0]}
    return possible


def _destination(refspec: str) -> str:
    """The branch that a refspec writes to, or "" for the one that is checked out."""
    name = refspec.removeprefix("+").rpartition(":")[2].removeprefix("refs/heads/")
    return "" if name in ("HEAD", "@") else name


def find(command: str) -> list[Push]:
    """Every push in the command."""
    found = []
    for match in PUSH.finditer(command):
        flags, names, words = set(), [], iter(_words(match["words"]))
        for word in words:
            if word in TAKES_VALUE:
                next(words, None)
            elif word.startswith("-"):
                flags.add(word.partition("=")[0])
            else:
                names.append(word)
        refspecs = names[1:]  # the first name is the remote
        branches = {_destination(refspec) for refspec in refspecs}
        if "" in branches or (not refspecs and "--tags" not in flags):
            branches = (branches - {""}) | _checked_out(command[: match.start()])
        short = "".join(flag[1:] for flag in flags if not flag.startswith("--"))
        force = "f" in short or any(flag.startswith("--force") for flag in flags)
        folder = FOLDER.search(match["options"])
        found.append(
            Push(
                folder=_words(folder[1])[0] if folder else "",
                branches=frozenset(branches),
                everything=bool(flags & EVERY_BRANCH),
                force=force or "--mirror" in flags or any(refspec.startswith("+") for refspec in refspecs),
            )
        )
    return found


def reaches(push: Push, protected: set[str], checked_out: Callable[[], str]) -> bool:
    """Whether it would change a protected branch. `checked_out` is only called if the push doesn't name its branch."""
    return push.everything or any((branch or checked_out()) in protected for branch in push.branches)

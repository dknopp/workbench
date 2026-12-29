---
name: review
description: "Walk the user through everything in Workbench that waits for them: plans to approve, pull requests to ship and blocked tasks. Use ONLY when the user types /workbench:review."
argument-hint: "[task]"
disable-model-invocation: true
---

# What waits for the user

Task (may be empty): `$ARGUMENTS`

## Start with a summary

Call `search` without a query. If nothing is in `ship`, `approval` or `blocked`, say so in one line and stop. Otherwise open
with a summary: how many there are of each, then one line per task with its number, its title and what the user has to do,
in the order below.

**Hint:** if a2ui-server (its `a2ui:show` skill or `a2ui` tools) or another skill or tool for displaying things is available,
use it to show everything that needs review at a glance, and give the user the link. Keep the summary in the chat to the
counts then. Without one, write the summary in the chat.

## Walk through them

Go through the tasks one at a time in the order below, or only the task that was named. For each one, call `task_open`, show
the user the short version, and wait for their decision. Record only what they decide, with `task_decide`.

**Hint:** with such a display, show each task in a panel of its own as the user gets to it, on the same page as the overview:
what it is, what they have to decide, and what they need to know for that. Update the overview after each decision.

1. **Ship:** pull requests, first those that other tasks wait for.
   * Show what changed and why, the evidence for each criterion, what the review said, and the state of the pull request's
     checks (`gh pr view`, `gh pr checks`).
   * Point out the criteria that only the user can check, and how.
   * The user merges it, or tells you to; Claude Code asks them to confirm a merge. Once it is merged: decision=shipped.
   * If it needs changes: decision=send_back, with what should change.
2. **Approval:** show the plan and its risks. decision=approve, or reject with what should change.
3. **Blocked:** show the reason and what was tried. Once the user has settled it: decision=unblock, with their answer as the
   text, because the next worker only sees that. If it shouldn't be done at all: decision=drop.

At the end, say which tasks are ready now.

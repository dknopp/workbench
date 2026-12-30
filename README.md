# Workbench

A working memory for coding work, shared by every Claude Code session on this machine. A session starts knowing what is in
progress, claims a task so that no other session takes it, records progress and evidence as it goes, and leaves lessons
that later sessions find by meaning.

It can also work through tasks on its own, with several background workers that each end in a pull request, and it helps keep
your tickets in GitHub Issues, Jira Cloud, Linear or Trac in line with the work.

MongoDB holds the state, a small MCP server enforces the rules, hooks make sure they are followed, and skills handle what
needs judgment.

**Status:** working memory, unattended runs and the ticket skills are built. Unattended runs have only had short live runs so
far. Tickets don't sync by themselves in both directions: Claude suggests the updates, and you agree to them.

## Install

You need [uv](https://docs.astral.sh/uv/), Git 2.38 or later, and Podman or Docker. Unattended runs
also need a way to open pull requests, such as the [GitHub CLI](https://cli.github.com/), signed in. So far Workbench has only
been used on Windows 11, with GitHub.

```powershell
claude plugin marketplace add dknopp/workbench
```

```powershell
claude plugin install workbench@workbench
```

Then open a new session in a repository and type `/workbench:setup`. The first time, that creates the database container
`workbench-db`, a download of about 1.4 GB. The first search or saved lesson downloads a small model (about 65 MB) that finds
text by meaning. It runs on your computer.

## Use

| You type | It does |
| --- | --- |
| `/workbench:setup` | Checks uv and Python, starts the database, writes `.workbench.toml`, and asks you to approve the check commands |
| `/workbench:plan [topic]` | Turns a conversation into tasks with checkable criteria |
| `/workbench:tickets [focus]` | Finds the project's issue trackers and links tasks to their tickets: see [Tickets](#tickets) |
| `/workbench:ticket-updates [task]` | Suggests ticket updates that match the work, and posts those you agree to |
| `/workbench:start 3 8h [name]` | Keeps 3 background workers busy with ready tasks for 8 hours. Also `wrap` (start nothing new) and `stop`. With a display such as [a2ui-server](https://github.com/dknopp/a2ui-server), it shows the run as a task board |
| `/workbench:review [task]` | Walks you through plans to approve, pull requests to ship and blocked tasks, with their ticket updates |
| `/workbench:ask [question]` | Answers from tasks, notes and lessons, with citations; without a question, the status |

Otherwise just ask: "work on T3". A task is finished only when the tree is clean, the approved checks passed on that exact
commit, every criterion has evidence, and there is a lesson or a reason for having none.

**Unattended runs** take tasks that end in a pull request, best made with `/workbench:plan`. Each worker has its own git
worktree and pushes checkpoints, so work that is cut off continues in the next run. Risky tasks can also get a reviewer. The
run ends with one summary, and nothing reaches your default branch without you. Start it in a session opened in the repository, in auto mode, and leave the app open. Worktrees with changes stay in
`.claude/worktrees/` afterwards.

**Feature branches** keep a run going when tasks build on each other. `/workbench:plan` gives such tasks a feature, and each one
lands on `wb/feature/<name>` as soon as it is finished, so the next can start while you are away. Work lands only if it
contains everything that landed before it and the checks passed on that exact commit; tasks with the review gate land after
the review passes. Each task still has a small pull request into the feature branch, which GitHub marks as merged when the
work lands. A last task brings the whole feature to you as one pull request, with everything you need to check. Your CI doesn't
hold up a landing: only the check commands in `.workbench.toml` do. A task that needs work from outside its feature starts with
the newest base branch merged in. If you drop every task of a feature, the one that ships it is dropped too. Without a
feature, a task that depends on another waits until you have merged that one.

**What always asks you:** approving a plan, dropping a task, taking a task over from another session, ending a run to start
another, approving check commands, merging a PR and pushing to the default branch. The guard matches command text, so it is
a safety net: turn on branch protection as well.

## Tickets

Two skills keep the tickets that other people read in line with the work. They are written for GitHub Issues, Jira Cloud, Linear
and Trac, and can use other trackers too. So far they have only been tried with GitHub Issues.

1. **Link:** `/workbench:tickets` finds the trackers your project uses, reads the open tickets, and suggests which task belongs
   to which. It changes nothing in the tracker. Tickets without a task can be planned with `/workbench:plan`.
2. **Update:** when a linked task is claimed, gets a pull request, is blocked, done or dropped, Claude suggests the smallest
   useful update: a status, a comment with the result or an open question, or closing the ticket. You can also ask for it with
   `/workbench:ticket-updates`.

Workbench has no connection to a tracker of its own and never asks for a password or token. It uses what you already have:
the tracker's plugin or MCP server, or a command-line tool such as `gh`. Without any of those, it writes the update for you to
paste.

**Nothing is posted until you agree to the text**, and each comment says that Claude posted it on your behalf. The one exception
is `auto_post` (see [Settings](#settings)): with it, the "in progress" status and pull request links go out without asking.
During unattended runs all other updates wait for `/workbench:review`, where one answer settles the task and its ticket.
The setting is in `.workbench.toml`, so if you commit that file, it applies to everyone who uses Workbench on the repository.

## Settings

`.workbench.toml`, read from the main checkout only. Everything but `repo` has a default.

```toml
[project]
repo = "owner/name"
base_branch = "main"

[checks]
commands = ["uv run pytest -q"]
timeout_minutes = 20        # per command

[gates]                     # defaults for tasks made for unattended runs; interactive tasks have none
review = false              # turn it on for single, risky tasks
ship = true
approval = false

[leases]
work = 180                  # minutes until an idle claim can be taken by someone else
review = 60

[review]
max_rounds = 2              # reviews that ask for changes before the task is blocked for you

[tickets]
auto_post = false           # true: set "in progress" and post pull request links without asking, signed as Claude's

[memory]
share = false               # recall lessons from, and offer them to, other projects that also set this
cap = 2000
recall = 5
recall_harness = 2
dedupe = 0.88
dedupe_harness = 0.85

[stop_check]
enabled = true
every_minutes = 45
```

Local files are in `~/.claude/workbench`: the connection string, the embedding model, backups (daily when used, the latest
seven are kept), and `guard.log`, which lists what the guard asked or refused.

## Development

```powershell
uv run --python-preference system --group dev python -m pytest -q -n 6
```

Add `-m vector` instead of `-n 6` for the real vector search indexes. The tests need the local database running, and use
throwaway databases in it. What was tried before building is in [docs/spikes.md](docs/spikes.md).

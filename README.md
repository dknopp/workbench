# Workbench

A working memory for coding work, shared by every Claude Code session on this machine. A session starts knowing what is in
progress, claims a task so that no other session takes it, records progress and evidence as it goes, and leaves lessons
that later sessions find by meaning.

MongoDB holds the state, a small MCP server enforces the rules, hooks make sure they are followed, and skills handle what
needs judgment.

**Status:** working memory and unattended runs are built; unattended runs have only had short live runs so far. Not built yet:
automatic two-way sync with issue trackers; for now the ticket skills suggest updates.

## Install

You need [uv](https://docs.astral.sh/uv/), Git 2.38 or later, and Podman or Docker. So far it has only been used on Windows 11.

```powershell
claude plugin marketplace add dknopp/workbench
```

```powershell
claude plugin install workbench@workbench
```

Then open a new session in a repository and type `/workbench:setup`. The first time, that
creates the database container `workbench-db`, a download of about 1.4 GB.

## Use

| You type | It does |
| --- | --- |
| `/workbench:setup` | Database, `.workbench.toml`, and your approval of the check commands |
| `/workbench:plan [topic]` | Turns a conversation into tasks with checkable criteria |
| `/workbench:tickets [focus]` | Finds the project's issue trackers (GitHub Issues, Jira Cloud, Trac, Linear) and links tasks to tickets |
| `/workbench:ticket-updates [task]` | Suggests ticket updates that match the work, and posts those you agree to. In unattended runs they wait for `/workbench:review` |
| `/workbench:start 3 8h` | Keeps 3 background workers busy with ready tasks for 8 hours. Also `wrap` (start nothing new) and `stop`. With a display such as [a2ui-server](https://github.com/dknopp/a2ui-server), it shows the run as a task board |
| `/workbench:review [task]` | Walks you through plans to approve, pull requests to ship and blocked tasks, with their ticket updates |
| `/workbench:ask [question]` | Answers from tasks, notes and lessons, with citations; without a question, the status |

Otherwise just ask: "work on T3". A task is finished only when the tree is clean, the approved checks passed on that exact
commit, every criterion has evidence, and there is a lesson or a reason for having none.

**Unattended runs** take tasks that end in a pull request, best made with `/workbench:plan`. Each worker has its own git
worktree and pushes checkpoints, so work that is cut off continues in the next run. Risky tasks can also get a reviewer. The
run ends with one summary, and nothing is merged without you: a task that depends on another waits until you have merged that
one. Start it in a session opened in the repository, in auto mode, and leave the app open. Worktrees with changes stay in
`.claude/worktrees/` afterwards.

**What always asks you:** approving a plan, dropping a task, taking a task over from another session, ending a run to start
another, approving check commands, merging a PR and pushing to the default branch. The guard matches command text, so it is
a safety net: turn on branch protection as well.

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

---
name: start
description: "Start, wrap up or stop an unattended Workbench run: background workers that do ready tasks until a time limit. Use ONLY when the user types /workbench:start."
argument-hint: "<workers> <hours>h [name] | wrap | stop"
disable-model-invocation: true
---

# Unattended run

Arguments: `$ARGUMENTS`

You are the dispatcher: you start agents and keep them supplied. Don't do, check or review their work yourself, and don't read
their transcripts. Your context has to last the whole run, so write one short line per turn.
Tasks of a feature land on its branch when they finish, so what waits for them is dispatched without the user.

* `4 8h`: 4 workers for 8 hours. A plain number is workers. If the workers or the hours are missing, ask.
  Any other words are the name of the work; without them it is the repository's name.
* `wrap`: `run` with action=wrap, then go on with "When an agent finishes".
* `stop`: go to "End".

## Start

1. Say how you read the arguments, with the clock time at which the run ends. Agents work without prompts only in auto mode:
   if this session isn't in it, tell the user to switch.
2. Call `run` with action=start, workers and hours.
   * If it says that another run is active, ask the user whether to end that one. Only on their yes, repeat it with
     replace=true.
   * If it returns a `warning`, show it, call `run` with action=end and stop here.
   * If it returns the summary of an earlier run, show it.
3. Create one recurring wake-up every 30 minutes with `CronCreate` (load it with ToolSearch if needed), with this prompt:
   the text under "Wake-up" with <run> filled in. Keep its id. If the tool isn't there, go on without it and tell the user
   that a crashed agent will only be noticed when another one finishes.
4. Call `task_claim` with run=<run>. Start every entry of `dispatch` with the Agent tool, all in one message, in the
   background: `agent` is the subagent_type; pass description, model and prompt exactly as they are.
5. Post the `ticket_posts`, if there are any: see "Ticket posts".
6. Say in one line what is running, and end your turn.

   **Hint:** if a2ui-server (its `a2ui:show` skill or `a2ui` tools) or another skill or tool for displaying things is
   available, first use it to show the run as a task board, once all agents are started. Title it `workbench run <name>`, and
   reuse the page if there is one with that title. Call `run` with action=board: it returns every task as a card, with a
   lane (`todo`, `doing`, `blocked`, `review` for what needs the user, `done`), a tag, a summary and links. Pass the cards on
   as they are and in that order. Above them, say what needs the user and when the run ends. Give the user the link.

   When an agent finishes, `task_claim` returns the `cards` that changed, with their `position` on the board, counted from 0.
   Replace only those and the line above them, in one small update. Don't wait for actions on the page.

## When an agent finishes

In one message, call `run` with action=usage and its job code and tokens (from the notification), and `task_claim` with the run
and `ended` = its job code. Do the same however the agent ended: Workbench knows whether it submitted. Then:

* `dispatch` has entries: start them, as above. Always a new agent, never an earlier one.
* `dispatch` and `running` are both empty: go to "End". What is left waits for the user.
* `verdict` is `wrap`: nothing new starts. End your turn, and wait for the running agents.
* `verdict` is `ended`: go to "End".

## Ticket posts

`task_claim` returns `ticket_posts` only if the project opted in to posting these without asking. After starting the agents,
make each post, and nothing else on any ticket:

* `status`: set the ticket to the tracker's own status or existing label for it. If it has none, skip it.
* `comment`: post it as it is, with <user> replaced by the user's name in that tracker (`gh api user` for GitHub).

Use what is installed for that tracker: its plugin, a connected MCP server, or its command-line tool. If a post fails, say so
in one line and go on: `/workbench:review` picks it up.

## Wake-up

> Workbench run <run>, wake-up. Call Workbench's `run` with action=status and run=<run>. Compare `running` with the agents
> that still run in this session; their descriptions name the task. Then call `task_claim` with run=<run> and `ended` = the
> job codes whose agent is gone, if any. Start every entry of `dispatch` as a background agent, with its agent as the
> subagent_type and its description, model and prompt as they are. Make the `ticket_posts`, if any: set that status, or post
> that comment with <user> replaced by the user's name in the tracker. If nothing is dispatched and nothing is running, if the
> verdict is ended, or if `minutes_left` is below -30: stop this run's agents, call `run` with action=end and run=<run>,
> delete this wake-up, and show the summary. Otherwise say one short line.

## End

1. Stop the agents of this run that are still running.
2. Call `run` with action=end. Delete the wake-up.
3. Show the summary as it is. Tell the user that `/workbench:review` walks them through what needs them.

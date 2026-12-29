# Spikes

Run 2026-12-29 on Windows 11 with Claude Code 2.1.316, before building step 1. "Docs" means code.claude.com/docs that day.

| # | Question | Answer | Status |
| --- | --- | --- | --- |
| S1 | Does `updatedInput` from `PreToolUse` reach a plugin's MCP tool? | The docs describe it for tools in general and don't mention MCP | **Open.** Needs a live session |
| S2 | Does blocking in `SubagentStop` keep a background plugin agent going? What is `agent_type`? | Docs: yes, with `decision` and `reason`; the agent's name comes in `agent_type`. Background plugin agents aren't mentioned | **Open.** Needs a live session, before step 2 |
| S3 | How long can one MCP tool call run? | Docs: about 28 hours, but a stdio call that is silent for 30 minutes is aborted. A longer per-server `timeout` lifts that too | Answered from the docs |
| S4 | Do sync tools block each other? | No. With `mcp` 2.4.1, two 4 s calls took 4.5 s together and a third answered in 0.01 s | Measured |

## What follows for the design

* **S1:** the guard fills in `session`. The fallback is built in as well: the session's id is in the first line of its
  opening context, and a call with neither `session` nor `worktree` is refused with an explanation of what to pass.
* **S3:** `.mcp.json` sets `timeout` to 2 hours. `task_verify` runs the checks directly and needs no polling. In a main
  session, a call longer than 2 minutes moves to the background, so the caller can go on editing meanwhile. `task_verify`
  therefore refuses the result if HEAD or a tracked file changed while the checks ran.
* **S4:** the tools are plain functions. `tests/test_server.py` checks that a slow `task_verify` doesn't hold up `search`.
* **Auto mode:** `updatedInput` without a `permissionDecision` can be denied, so the guard returns both or neither.

## Measured

Hook time per call, warm, including `uv`: `guard.py` 0.5 s, `stopcheck.py` 0.6 s, `context.py` 1.7 s.

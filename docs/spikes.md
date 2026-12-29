# Spikes

Run 2026-12-29 on Windows 11 with Claude Code 2.1.316, before building step 1; S1 and S2 with 2.1.358, before step 2. "Docs" means code.claude.com/docs that day.

| # | Question | Answer | Status |
| --- | --- | --- | --- |
| S1 | Does `updatedInput` from `PreToolUse` reach a plugin's MCP tool? | Yes. A main session called `task_add` and `task_claim` with neither `session` nor `worktree`, and the claim was stored under its session id | Measured live |
| S2 | Does blocking in `SubagentStop` keep a background plugin agent going? What is `agent_type`? | Yes, and it can still call MCP tools and Bash afterwards. `agent_type` is `workbench:worker` | Measured live |
| S3 | How long can one MCP tool call run? | Docs: about 28 hours, but a stdio call that is silent for 30 minutes is aborted. A longer per-server `timeout` lifts that too | Answered from the docs |
| S4 | Do sync tools block each other? | No. With `mcp` 2.4.1, two 4 s calls took 4.5 s together and a third answered in 0.01 s | Measured |

## What follows for the design

* **S1:** the guard fills in `session`, and that works. The fallback stays: the session's id is in the first line of its
  opening context, and a call with neither `session` nor `worktree` is refused with an explanation of what to pass.
* **S2:** the dispatcher needn't message an agent that forgot to submit; the hook does it. Seen in the same run, with a
  background agent that has `isolation: worktree`:
  * A hook's `matcher` must be the full `workbench:worker`; `worker` never matched.
  * The hook gets the agent's worktree as `cwd`, `<repo>/.claude/worktrees/agent-<agent_id>`, and the same `agent_id`.
  * `stop_hook_active` is false at the first stop and true after a block.
  * A hook that kept blocking was overruled: the agent ended at the ninth block in a row without a tool call between them.
  * `additionalContext` from `PostToolUse` reaches a background agent, so it can be told that time is up.
  * The session hears that the agent finished only when it really ends, with its last message.
  * Such an agent can't start from a session opened in a folder that isn't a git repository, such as a parent of several.
* **S3:** `.mcp.json` sets `timeout` to 2 hours. `task_verify` runs the checks directly and needs no polling. In a main
  session, a call longer than 2 minutes moves to the background, so the caller can go on editing meanwhile. `task_verify`
  therefore refuses the result if HEAD or a tracked file changed while the checks ran.
* **S4:** the tools are plain functions. `tests/test_server.py` checks that a slow `task_verify` doesn't hold up `search`.
* **Auto mode:** `updatedInput` without a `permissionDecision` can be denied, so the guard returns both or neither.

## Measured

Hook time per call, warm, including `uv`: `guard.py` 0.5 s, `stopcheck.py` 0.6 s, `context.py` 1.7 s.

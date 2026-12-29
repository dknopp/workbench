---
name: setup
description: "Set up Workbench in this repository: a check of uv and Python, the local database, .workbench.toml, and approval of its check commands. Also after a change to those commands. Use ONLY when the user types /workbench:setup."
disable-model-invocation: true
---

# Workbench setup

`ADMIN` below stands for this command, run from the repository:
`uv run --quiet --python-preference system --script "${CLAUDE_PLUGIN_ROOT}/src/run_admin.py"`

1. **Check `uv` and Python.** Run each command below: being found on the PATH isn't enough, because on Windows `python` can
   be a shortcut to the Microsoft Store that only prints "Python was not found". Tell the user the result of each.
   * `uv --version`. If it fails, stop: the server, the hooks and `ADMIN` all need `uv`. Point the user to
     https://docs.astral.sh/uv/ and ask them to open a new session afterwards.
   * `python --version`; if that fails, `python3 --version`, then `py --version`. Say which name works.
   * `uv run --no-project --python-preference system --python ">=3.11" python --version`: the Python that Workbench uses.
     If it fails, stop and show the error. If only this one works, say that Python isn't on the PATH and that Workbench
     works without it, and go on.
2. **Check** that this is a git repository. If the session is in a parent folder, ask which repository, and pass its path
   to the commands that take one.
3. **Database:** `ADMIN up`. It needs Podman or Docker.
   * The first time, it creates the container `workbench-db`, which downloads about 1.4 GB, so tell the user before you
     run it.
   * If it fails, show the error. `ADMIN status` shows the state.
4. **Settings:** if there is no `.workbench.toml` in the main checkout, find how this project runs its tests and linter
   (README, CI, package files), propose the commands, and once the user agrees run
   `ADMIN init . --check "<command>" --check "<command>"`. If the file exists, leave it as it is.
5. **Approve the checks.** Show the user the exact `commands` from `.workbench.toml`, and say that `task_verify` runs them
   without a permission prompt. Then run `ADMIN approve-checks .`; Claude Code asks the user to confirm.
6. **Tell the user:**
   * Commit `.workbench.toml` or add it to `.gitignore`. While it is untracked, the working tree isn't clean and no task
     can be verified. The same goes for `.claude/worktrees/`.
   * Workbench's guard asks before merges and pushes to the default branch, but it only matches command text. Recommend
     GitHub branch protection for the default branch.
   * Pushing branches and opening pull requests without a prompt relies on auto mode.
   * Sessions opened from now on start with the state of the work. `/workbench:plan` creates the first tasks.

---
name: plan
description: "Turn a conversation into Workbench tasks with criteria, approach, dependencies and gates. Use ONLY when the user types /workbench:plan."
argument-hint: "[topic]"
disable-model-invocation: true
---

# Plan tasks with the user

Topic (may be empty): `$ARGUMENTS`

Whoever builds a task sees only what you write in it: not this conversation, and no other planner checks it. The user is
here now, so ask now.

1. **Look first.** Call Workbench's `search` without a query for the open tasks, then with the topic for earlier work and
   lessons. Read the code the work touches, so that your questions are specific.
   Ask the user whether to look at the open tickets too (GitHub Issues, Jira Cloud, Trac, Linear or another tracker):
   they often hold the reason and the details. If so, find them as `/workbench:tickets` describes.
2. **Ask** what you can't settle from the code, a few questions at a time.
   When you discuss options, a design or a list of changes, and a display skill or server is available (such as
   `a2ui:show`), show them there: a comparison, diagram or table is easier to judge than a long message.
3. **Split** the work into tasks. Each one:
   * fits in a single pull request;
   * has **criteria that can be checked by running something**: "an expired token returns 401", not "handles tokens well".
     They can't be changed once created;
   * has a `description` with the context, the decisions made here and why, the files involved, the approach, how to test
     it, and what is out of scope;
   * depends on every other task that touches the same files, as well as those whose result it needs.
4. **Attended or not.** Ask the user whether the tasks are for unattended runs (`/workbench:start`). If so, pass
   `unattended`: each ends in a pull request that the user merges. The worker can't ask anyone, so leave nothing open. Tasks
   that wait for others can only start once the user has merged those, so keep chains short.
5. **Gates.** Interactive tasks have none by default: finishing one makes it done. Unattended ones have `ship`. Turn on
   * `approval` for public APIs, security boundaries, data migrations and concurrency: the plan waits for the user;
   * `ship` when it should end in a pull request that the user merges;
   * `review` for unattended tasks that are risky: security, permissions, money, data that could be lost, concurrency, or
     code that much else depends on. Another agent then reviews the work before the user sees it, which costs about as much
     as another worker, so leave it off for the rest. Never for interactive tasks: only a run starts reviewers.
6. **Show the draft** (title, criteria, dependencies, gates, with the reason for each gate) and wait for the user's
   go-ahead.
7. **Create** them all with one `task_add` call, using `ref` for dependencies between them. Link each task that came from a ticket with
   `task_link`. Report the numbers. A task is
   started with `task_claim`, in this session or any other.

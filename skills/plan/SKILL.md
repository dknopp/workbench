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
   * depends on the tasks whose result it needs: see step 5.
4. **Attended or not.** Ask the user whether the tasks are for unattended runs (`/workbench:start`). If so, pass
   `unattended`. The worker can't ask anyone, so leave nothing open.
   * If any of them depend on each other or touch the same files, give them a `feature`, a short name. Each lands on that
     feature's branch as soon as it is finished, and the next starts without the user. Workbench adds a last task that brings
     the branch to the user as one pull request.
   * Tasks that have nothing to do with each other need no feature: each ends in a pull request of its own. A task that
     depends on another then waits until the user has merged that one.
   * Keep a feature to what the user can review and merge as a whole. Plan separate goals as separate features.
5. **Shorten the longest chain.** It decides how long the work takes, however many workers there are.
   * For every dependency, name what the task needs from the other: a type, a function, a route, a table. If you can't name
     it, drop the dependency.
   * In a feature, sharing files is no reason to wait: the later worker merges the earlier work in before its own lands. Only
     if two tasks would rewrite the same code, make them one task or put them in order. Without a feature, tasks that touch
     the same files must still depend on each other, because nobody is there to resolve the conflict.
   * If several tasks wait for a small part of a big one, move that part into a task of its own that comes first: the shared
     types, the interface, the empty routes and pages, the common component. Write the exact names and signatures into the
     descriptions of all tasks that use them, so that they fit together.
   * Give each task its own files where you can, and say in its description which ones other tasks work on at the same time.
   * Don't split work only to keep workers busy. Every task costs an agent that has to read the code again, so a split must
     shorten the longest chain or make a pull request that is too big reviewable. Some work is a chain: leave it one.
6. **Gates.** Interactive tasks have none by default: finishing one makes it done. Unattended ones have `ship`, except in a
   feature, where only the last task has it. Turn on
   * `approval` for public APIs, security boundaries, data migrations and concurrency: the plan waits for the user;
   * `ship` when a task without a feature should end in a pull request that the user merges;
   * `review` for unattended tasks that are risky: security, permissions, money, data that could be lost, concurrency, or
     code that much else depends on. Another agent then reviews the work before the user sees it, which costs about as much
     as another worker, so leave it off for the rest. In a feature, others build on the work before the user sees it, so also
     turn it on for the task that most others wait for. Never for interactive tasks: only a run starts reviewers.
7. **Show the draft** and wait for the user's go-ahead:
   * each task's title, criteria, dependencies with what it needs from each, and gates with the reason for each;
   * the waves: which tasks can run at the same time, wave by wave. Then the longest chain, and how many workers are of use,
     which is the size of the biggest wave;
   * for a feature, that its tasks land on its branch without asking, and that the user merges once at the end.
8. **Create** them all with one `task_add` call, using `ref` for dependencies between them. Link each task that came from a
   ticket with `task_link`. Report the numbers. A task is started with `task_claim`, in this session or any other.

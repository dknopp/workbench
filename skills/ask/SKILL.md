---
name: ask
description: "Answer a question from Workbench's tasks, notes and lessons, with citations, or show the current status. Use ONLY when the user types /workbench:ask."
argument-hint: "[question]"
disable-model-invocation: true
---

# Ask Workbench

Question: `$ARGUMENTS`

**No question, or one about the current status:** call `search` without a query. Report first what needs the user (tasks
in `approval`, `ship` and `blocked`), then what is in progress, then what is ready. Stop there.

**Otherwise:**

1. Call `search` with the question, and once or twice more with other wording or the likely file or area.
2. For tasks that look relevant, or that the question names, call `task_open`, at most three.
3. Answer from what came back, briefly. Cite each claim: `(T12)`, or `(lesson <id>)`. Lessons are hints: say so if the
   answer rests on one alone.
4. If nothing bears on the question, say that Workbench has nothing stored on it. Don't fill the gap from general
   knowledge.

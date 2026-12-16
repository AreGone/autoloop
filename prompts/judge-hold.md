Holding tasks, not the loop. This loop does not stop for a question that
only some tasks need (BLOCK_SCOPE=task). For each question you pass to the
owner with "Judge: cannot answer: ...", add one more line directly under
the Judge: line:

"Holds: <task ids>" names every task of PROGRESS.md that is not yet
verified and cannot be done, continued or verified rightly without the
answer: the task that raised the question, every task whose brief builds on
that task's result or on the thing the question decides, and every task
that changes the same files in a way the answer could turn around. The loop
goes on with the other tasks and comes back to these when the owner has
answered.

"Holds: all" when the question decides something the whole milestone rests
on (its scope, its acceptance, a fixed fact, the plan itself), when it was
raised by the planning run or by the wrapper ("no progress after ... runs",
"CI is still red ..."), when no task of PROGRESS.md is left that is
independent of it, or when you are not sure which tasks depend on it. The
loop then waits for the owner as before.

Read the briefs before you name the tasks: a task later in the list usually
builds on the ones before it. Holding one task too many costs a little
time; holding one too few has the loop build on a guess. A question you
mark "Judge: proceed as proposed: ..." needs no Holds: line.

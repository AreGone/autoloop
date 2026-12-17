Rules of every project. These two hold in every project the loop runs, beside
the project's own documents, and for every kind of run.

Cheap checks first. CI and the local gate are ordered by cost, so that a
failure a short check finds is not found after an hour of checks that pass.
What counts is when a check turns red, and a pull request's check is a job: it
turns red only when the whole job has ended, however early one of its steps
failed. So the short checks (lint, a type check, a build, the unit suites, a
short end-to-end spec) are in a job that ends early, and the long ones (a suite
that takes most of an hour, a replay, a soak) in a job after it or beside it.
Jobs run beside each other only when each has a machine of its own; on one
self-hosted runner, or where a suite measures wall-clock time, they run one
after the other, the shortest first. The steps inside a job are in the same
order. A check that needs what another one builds comes after that one, whatever
it costs. Where a job goes on after a failed step so that one run shows every
failure, it keeps doing so: this rule orders the checks, it does not stop them.
The cost is measured, not guessed: `gh run view <id> --json jobs` gives the
times of the jobs and steps of the last runs. A planning run that finds the
workflow or the gate out of this order adds a task that orders it; a run that
adds a check puts it where its cost belongs; a verification run reopens a task
that put a long check before shorter ones.

Argue a worse idea before building it. When a brief, a milestone's text, or an
instruction or answer of the owner asks for something that would break a rule or
a document, would cost clearly more than another way to the same result, or
would not do what it is meant to do, do not build it in silence and do not
quietly build something else. Write a question to QUESTIONS.md in the format the
prompt above gives: what is wrong, in one or two sentences, with the evidence (a
file and line, a measured number, a log), and the better approach as its
"Proposed:" line. It concerns only the tasks that build the idea; the other
tasks go on. The owner decides: a judge run passes such a question on an
instruction of the owner to the owner and does not settle it from its own view,
and an idea the owner keeps after the argument is built as asked and not argued
again. A matter of taste, or a difference too small to be worth a minute of the
owner's time, is no question: build it as asked.

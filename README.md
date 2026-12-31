# Autoloop: unattended development runs

The shared core of the autonomous loop that Claude Code projects run
unattended. A project checks this repository out as a git submodule under
its autoloop directory (by default `tools/autoloop/core`) and keeps its own
prompts, settings, logs and archive next to it. Nothing project-specific
lives here; nothing is written here at run time.

Three kinds of Claude Code run share `PROGRESS.md` as their state and git
commits as their checkpoints; a fourth, the judge, answers the questions the
others raise. The wrapper decides which run comes next from the first three
lines of `PROGRESS.md` and the task checkboxes; no run is a continued
session, so each one starts from the project's `CLAUDE.md` and the task
entry. A run works in the foreground only, because nothing wakes a run that
ended its turn to wait: it has no `Agent` or `Workflow` tool (a subagent runs
in the background), none of the tools that wait for a later turn (`Monitor`,
`ScheduleWakeup`, `CronCreate`, `RemoteTrigger`; `RUN_DISALLOWED_TOOLS`), and
the Bash tool's background mode is off (`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS`).
In exchange a run can keep a long command in the foreground: the wrapper sets
`BASH_MAX_TIMEOUT_MS` to the stage timeout (unless the environment already
sets it), so a suite that takes an hour runs with an explicit `timeout`.
Every run is told so on top of its prompt, by `prompts/run.md` (the core's,
or the project's file of that name).

Every run is also told the rules of every project, `prompts/rules.md`, which
no project file replaces. Cheap checks first: CI and the local gate are
ordered by cost, the short checks in a job that ends early and the long ones
after it or, where each job has its own machine, beside it, because a pull
request's check turns red only when its whole job has ended and the loop acts
on the first red check; the planning run adds a task when the workflow is out
of this order, and the verification run reopens a task that put a long check
before shorter ones. Argue a worse idea before building it: a run that is
asked for something that breaks a rule, costs clearly more than another way
or would not do what it is meant to do writes a question with the evidence
and the better approach, which holds only the tasks concerned; the owner
decides, and an idea the owner keeps is built as asked and not argued again.

```text
kickoff.sh loop
  ├── STATUS BLOCKED         -> judge run (JUDGE_MODEL, prompts/judge.md): answers each open question
  │                             that the project's documents settle, with its source, in QUESTIONS.md
  │                             and DECISIONS.md; marks the rest "Judge: cannot answer: ..." for the
  │                             owner. All answered: STATUS RUNNING, continue. Otherwise the open
  │                             questions go to Telegram (qa.py); the loop waits for "Q<n> <answer>"
  │                             replies, records them, sets RUNNING, continues; exit 2 only without
  │                             Telegram or after ANSWER_WAIT_S. Answers and passes: log/judge.log
  │   ANSWER_MODE=provisional -> a question the judge marks "Judge: proceed as proposed: ..." is answered
  │                             with its own proposal, provisionally, and the loop goes on; the owner is
  │                             told and confirms ("Q<n> ok") or overrules ("Q<n> <answer>") whenever:
  │                             the chat is read before every run. An overruling adds a task that changes
  │                             what was built on the proposal and reopens a milestone that was done
  ├── STATUS MILESTONE_DONE  -> archive PROGRESS.md, QUESTIONS.md, the pull request body and the
  │                             acceptance result under archive/<milestone>/ (+ a HISTORY.md line,
  │                             wrapped at 80 columns),
  │                             push the branch, open the pull request (gh), Telegram the URL, watch
  │                             its checks: a red check reopens the milestone (below); green waits
  │                             for the merge (MILESTONE_MERGE=squash, merge or rebase: the loop merges
  │                             it itself), tags it milestone/<id>, then starts the next milestone of
  │                             MILESTONES.md on autoloop/<next> from the merged base branch with fresh
  │                             PROGRESS.md and QUESTIONS.md; exit 0 after the last one
  │   LOCAL_GATE_BEFORE_PR=1  -> LOCAL_GATE runs on the finished milestone before the pull request is
  │                             opened, once per state of the code; red reopens the milestone like a
  │                             red check, without the round trip through CI
  │   red check on the PR     -> the failed job log is saved under log/ci-<milestone>-<sha>.log once the
  │                             run has ended (waited for up to CI_LOG_WAIT_S; after that the failed
  │                             job's own log is saved, which GitHub has before the run ends), a task
  │                             "Make CI green" (ci_task.py) is added with the first error lines and
  │                             an acceptance that re-runs the failed make targets, STATUS
  │                             RUNNING, Telegram; task and verify runs handle it, the planning run
  │                             re-runs the acceptance, the loop pushes and watches again; after
  │                             CI_REOPEN_LIMIT such tasks in one milestone: STATUS BLOCKED with a question
  │   CI refused (billing)   -> every failing check is a job GitHub would not start for a failed payment
  │                             or the spending limit (its annotation says so): the checks are not
  │                             relied on; LOCAL_GATE runs once per head (log/local-gate-<sha>.log);
  │                             green waits for the merge, red is the check "local-gate" and reopens
  │                             the milestone like a red check
  │   green with warnings    -> the run's warning annotations are saved under log/ci-annotations-<sha>.txt
  │                             and the milestone reopened once per set so the planning run considers
  │                             them: a task, a question, or a Log line saying why nothing is needed
  ├── no tasks               -> plan run    (PLAN_MODEL, prompts/plan.md)
  ├── a [x] task unverified  -> verify run  (VERIFY_MODEL, prompts/verify.md)
  ├── [!] or [ ] or [~] task -> task run    (TASK_MODEL or the task's model: line, prompts/task.md)
  └── all verified           -> plan run runs the milestone acceptance
usage limit  -> sleep until reset (or default, doubling); exit 4 when longer than LIMIT_NOTIFY_HOURS
iteration cap -> after MAX_ITERATIONS stages in a row that verified no task (the count starts again with every
                task verified, with the next milestone and at every start of the wrapper) the wrapper exits 0: STATUS RUNNING becomes STOPPED with a Log
                line (committed, Telegram), so PROGRESS.md and the hourly report show the loop is down; the
                next start sets RUNNING and continues. BLOCKED and MILESTONE_DONE are left as they are
held tasks   -> with BLOCK_SCOPE=task: a question the judge passes to the owner with "Holds: T1.2 T1.3" holds those
                tasks only: STATUS goes back to RUNNING, the owner gets the question, every run is told to leave
                the held tasks alone and the loop works on the others; the chat is read before every run, and
                an answer frees its tasks. When only held tasks are left the loop waits for the owner (stage
                "held"). "Holds: all", or no Holds: line, blocks the loop as before
pre-verify   -> with PRE_VERIFY: before a verify run the wrapper runs that command itself on the task marked
                done; red reopens the task ([!], the output's last lines as its notes) without a verify run,
                at most PRE_VERIFY_LIMIT times a task; green is told to the verify run
escalation   -> with REOPEN_ESCALATE_AFTER=<n>: a task with n "Reopen T<id>" commits is implemented by
                ESCALATE_MODEL from then on (a task's own model: line wins)
gate         -> with GATE_EVERY=<n>: LOCAL_GATE runs after every n verified tasks of a milestone, between two
                runs; red adds the task "Make the gate green" before the first open task
no progress  -> after NO_PROGRESS_LIMIT runs without a commit: STATUS BLOCKED with a question that names
                the last result file and quotes what that run said (RUN_REASON_CHARS, 700); the
                Telegram message carries the same quote; the judge reads it first, then the owner;
                the second such block in one run goes to the owner directly
orphan field -> a task field outside a task or repeated within one. Left by the run that just ended:
                PROGRESS.md is restored from the commit before it (committed, Telegram) and the stage
                runs again, up to PROGRESS_REPAIR_LIMIT (2) runs in a row. Found at the start of a
                pass otherwise (a hand edit, or the limit reached): log, Telegram, exit 3
Dependabot   -> its pull requests on the base branch are looked at before every run and on every poll while
                a milestone's pull request waits: a green, mergeable one is merged (DEPENDABOT_MERGE: squash
                by default; report only tells the owner) and the base branch merged into the milestone branch,
                pushed when the milestone's pull request is open; on a red one the project's DEPENDABOT_FIX command, when set, runs first
                in a checkout of its head and what it changes (paired pins, the documents that state a version) is pushed to
                Dependabot's branch, once per head commit; a red one it does not help goes to the judge once per head
                commit (DEPENDABOT_TRIAGE=judge, prompts/dependabot.md): flaky has its failed jobs run again
                once, broken or unclear is told to the owner with the judge's reason or, with
                DEPENDABOT_RED=task, becomes the first open task of the milestone (the run finds the cause
                and makes the update pass on the milestone branch), and it is never merged while red; one the merge failed on and a base branch that conflicts are told to the owner
                once and left; one still being checked waits
base branch  -> fetched before every run, on every poll while a milestone's pull request waits and every
                MERGE_POLL_S while the loop waits for an answer: when it moved (a push, a pull request
                merged by hand) it is merged into the milestone branch, pushed when the milestone's pull
                request is open, so the runs and the staging carry everything on it; uncommitted work of
                a run postpones the merge to the next pass; a conflict is told once and left
staging      -> with STAGING_UP: the project's services run next to the loop on free ports, one per name in
                STAGING_SERVICES (STAGING_PORT_<NAME>, the first free at or above STAGING_PORT_BASE, kept in
                log/staging.ports), started with the loop and brought up to date after every commit; the
                owner gets the URLs once and hears when a service stops answering or STAGING_UP fails;
                STAGING_DOWN runs when the loop exits (not with STAGING_KEEP=1); STAGING_CHECK runs after each STAGING_UP and is
                let finish before the next one
telegram.sh status (the hourly timer) reads PROGRESS.md, git log, log/judge.log since the last report, gh and
                log/staging.ports
```

## How a project uses it

```text
<project>/tools/autoloop/
  core/                 this repository, as a submodule
  kickoff.sh            exec "$(dirname "$0")/core/kickoff.sh" "$@"
  telegram.sh           exec "$(dirname "$0")/core/telegram.sh" "$@"   (the prompts name this path)
  hooks/guard.sh        exec "$(dirname "$0")/../core/hooks/guard.sh"  (named in .claude/settings.json)
  hooks/rules.sh        optional: the project's own guard rules, sourced by the shared guard
  prompts/plan.md, task.md, verify.md   the project's master prompts (judge.md and dependabot.md optional; core's are the default)
  autoloop.env.example  the settings the project changes; autoloop.env (git-ignored) holds the real values
  log/                  git-ignored: one JSON result per run, kickoff.log, judge.log, the CI logs, evidence,
                        the staging's log and ports, the agent tools' shims, graph and log
  archive/<milestone>/  committed: each finished milestone's PROGRESS.md, QUESTIONS.md, pull request body, acceptance
```

The wrapper finds the project directory as the parent of its own checkout
and the repository root with `git rev-parse --show-toplevel` from there;
`AUTOLOOP_DIR` and `AUTOLOOP_REPO` in the environment override both. The
three wrappers keep every documented path (`tools/autoloop/kickoff.sh`,
`tools/autoloop/telegram.sh photo ...`, the hook command in
`.claude/settings.json`) valid, so adopting the core changes no document and
no permission file.

To adopt it in a project:

```bash
git submodule add https://github.com/AreGone/autoloop.git tools/autoloop/core
printf '#!/usr/bin/env bash\nexec "$(dirname "$0")/core/kickoff.sh" "$@"\n' > tools/autoloop/kickoff.sh
printf '#!/usr/bin/env bash\nexec "$(dirname "$0")/core/telegram.sh" "$@"\n' > tools/autoloop/telegram.sh
printf '#!/usr/bin/env bash\nexec "$(dirname "$0")/../core/hooks/guard.sh"\n' > tools/autoloop/hooks/guard.sh
chmod +x tools/autoloop/kickoff.sh tools/autoloop/telegram.sh tools/autoloop/hooks/guard.sh
cp tools/autoloop/core/autoloop.env.example tools/autoloop/autoloop.env   # fill it; git-ignored
```

Clones need the submodule: `git clone --recurse-submodules`, or
`git submodule update --init` in an existing clone, and `submodules: true`
on the checkout step of CI. To take a newer core in a project:
`git -C tools/autoloop/core pull origin main`, then commit the submodule
pointer (`git add tools/autoloop/core`) like any file.

What the project must provide: `PROGRESS.md` with the `STATUS`, `MILESTONE`
and `UPDATED` header lines and the task format the prompts describe;
`MILESTONES.md` with one `## M<n>: title` heading per milestone;
`QUESTIONS.md` with `## Q<n>` sections that end in an `Answer:` line, each
id one above the highest in the file and never reused (a new milestone's
file keeps the highest id of the questions that left it in a `Last id used:
Q<n>` line, which counts as in the file);
`DECISIONS.md` with a `## 3. Process` heading, before which answers are
recorded as table rows; `HISTORY.md`; a `CLAUDE.md` the runs start from,
which states the two rules of `prompts/rules.md` in the project's own words
so that they also hold in a session outside the loop; a CI workflow and a
gate ordered as the first of them says; a lint gate the task prompt names;
`gh` logged in for pull requests.

## Models and runs

The planning, verification and judge runs use the strong model (Opus by
default; `PLAN_MODEL`, `VERIFY_MODEL` and `JUDGE_MODEL` must name a Fable or
Opus model, otherwise the wrapper exits 3), the implementation run uses
Sonnet unless the task's `model:` line names another alias; `kickoff.sh`
reads the line of the task the implementer will pick. The brief written by
the planner is what makes a task Sonnet-sized.

The judge run answers a question only when the project's documents settle
it or when it is an engineering choice inside what they allow, and every
answer names its source: the `Answer:` line reads
`... (judge, <date>)` and the DECISIONS.md row ends in `(judge)`, so the
owner can see what was decided for them and overrule it. An answer that
adds a task also adds its entry to PROGRESS.md, since no other run would
write it before the milestone closes. A question that
would change a fixed fact, needs something only the owner has, asks a
preference, or leaves the judge unsure is passed with a
`Judge: cannot answer: <why>` line and sent to Telegram with that line in
it. The wrapper, not the model, keeps the books: `qa.py judged` compares
the questions before and after the run, appends each answer and each pass
to `log/judge.log`, reconciles `STATUS` with the file, and reports to
Telegram at once. A judge run that changes nothing sends the questions to
the owner; the judge is never asked twice about the same set in one run of
the wrapper.

The judge also triages a red pull request of Dependabot, once per head
commit (`DEPENDABOT_TRIAGE=judge`, the default; `off` only tells the owner).
The wrapper saves the failed jobs' log and the pull request's diff under
`log/` (`dependabot-<number>-<sha>.log` and `.diff`) and appends the pull
request's facts to `prompts/dependabot.md`; the run changes nothing and ends
with a `VERDICT:` line (`flaky`, `break` or `unsure`) and a `REASON:` line,
which the wrapper reads from the run's result file. `flaky` has the failed
jobs run again once (`gh run rerun --failed`): green is then merged like any
other, red again is left. `break`, `unsure` and a run that names no verdict
leave it too. What is left is told to the owner with the reason
(`DEPENDABOT_RED=report`, the default) or made a task of the current
milestone (`DEPENDABOT_RED=task`, written by `add_task.py` and placed before
the first open task): its brief names the saved log and diff and the judge's
reason, and has the run find the cause, write the update on the milestone
branch and change what it needs to pass, so the update reaches the base
branch with the milestone and Dependabot closes its pull request. One task
per pull request; while the milestone is `MILESTONE_DONE` the task waits for
the next one. The judge never
merges, fixes or closes anything, and the log and the diff, which come from
outside the repository, can move it to nothing more than that one re-run.
Checks GitHub refused to start for billing are told to the owner without a
judge run. Each verdict is a line in `log/judge.log`, so the hourly report
carries it.

The hourly status report (`telegram.sh status`, fired by the
`<name>-status.timer` unit) carries the milestone, the task counts (open,
in progress, reopened, done, and among the done ones how many still await
their verify run), the number of open Dependabot pull requests when `gh`
can list them, the commits since the last report, the judge's answers
and passes since the last report, and the staging's services with whether
each answers when the loop has one; `log/status.last` remembers when the
last one went out.

## Waiting less

Four settings take the owner out of the loop's path; each is off by default.

`ANSWER_MODE=provisional`: the judge prompt gains
`prompts/judge-provisional.md`. For a question it passes to the owner the
judge also decides whether going ahead on the question's own `Proposed:`
line is cheap to undo (it stays inside the repository, contradicts no rule
or fixed fact, needs nothing only the owner has, weakens no test or gate),
and marks it `Judge: proceed as proposed: <why>`. The wrapper then records
`Answer: Proceed as proposed: ... (provisional, <date>)` and a DECISIONS.md
row ending in `(provisional)`, tells the owner, and the loop runs on. A
question the judge marks `cannot answer` blocks as before. The owner's
reply is read before every run and on every poll of a waiting pull request:
`Q<n> ok` (or the button) confirms, any other `Q<n> <answer>` overrules: the
answer and the row are replaced and a task, placed before the first open
one and run on the planning model, reads the commits since the provisional
answer and changes what follows the proposal; a milestone that was done is
reopened for it. Provisional answers nobody confirmed are listed in the
hourly report and kept in the next milestone's `QUESTIONS.md`, so a late
reply still finds them.

Every question sent to the chat carries an "Accept proposed" button when it
has a `Proposed:` line; one tap answers it.

`MILESTONE_MERGE=squash` (or `merge`, `rebase`): the loop merges the
milestone's pull request itself once the checks of its head are green (or
the local gate, when GitHub refused CI), and starts the next milestone. A
merge GitHub refuses (a required review, a forbidden method) is told once
and waited for. A red check never merges.

`LOCAL_GATE_BEFORE_PR=1`: `LOCAL_GATE` runs on the finished milestone before
the pull request is opened. Red reopens the milestone with the same fix
task a red check gets; green is remembered for that state of the code.

`DEPENDABOT_RED=task`: see "Models and runs" above.

## Several loops on one project

With `BOARD_BRANCH` set (`autoloop-communicate`), loops on different
machines, or in different checkouts, build different milestones of one
project. Empty, the default, means this loop is the only one, and nothing
below happens.

The board is that branch of the project's own remote: an orphan branch,
never merged, with one file for each claimed milestone (`claims/M22`: the
loop's name, when it was last seen, its question numbers). Only the wrapper
writes it (`board.py`), in a clone of its own under `log/board`; no run sees
it. Name it so that no workflow of the project starts on it: a workflow on
`autoloop/**` does not match `autoloop-communicate`.

**Claims.** A loop claims a milestone before it builds it. When two loops
push a claim at once, git refuses one of them, and that loop chooses again.
It takes the first milestone of the base branch's MILESTONES.md, in file
order, that is not finished (no archive on the base branch), not claimed,
and whose dependencies are finished. A line of its own in the milestone's
section names them:

```markdown
## M32: camera findings on the tablet

depends: M17
```

`depends: none` is allowed. A milestone without the line, or with one that
is not a plain list of ids, depends on every milestone before it, so
without any such line the loops never run side by side. When none is free
the loop says so once and asks again every `MERGE_POLL_S`; when none is
left to claim it exits. The claim goes away once the milestone is merged.

**A loop that is gone.** Every loop refreshes its claim each
`BOARD_BEAT_S` seconds, also during a long run or a usage limit. A claim
silent for `BOARD_STALE_H` hours is told to the owner once, by each other
loop, and never taken over: the machine may only be asleep, with work it has
not pushed. To free the milestone:

```bash
python3 -I tools/autoloop/core/board.py list
python3 -I tools/autoloop/core/board.py release M22
```

`--force` releases a claim that is not silent yet; stop its loop first. A
loop that finds its claim gone stops before its next run. A released
milestone whose branch was pushed is taken up from there; work that was
never pushed stays on the old machine.

**Merging what another loop finished.** The base branch then carries another
milestone's working files. The merge into the milestone branch keeps this
milestone's PROGRESS.md and QUESTIONS.md (the other's are in its archive), so
an edit of these two files on the base branch does not reach a running loop.
In DECISIONS.md and HISTORY.md it keeps the lines both sides added at one
place. Every other conflict, and a line both sides changed, is the owner's, as
without a board.

**Question numbers.** Each claim gets a block of 100 above every block given
before, so two loops never give one number to two questions.

**What each loop needs of its own:** `LOOP_NAME`, a Telegram bot, and its
own staging address. Let one loop look after Dependabot
(`DEPENDABOT_MERGE=ignore` in the others) and one report to Sprintly, whose
board assumes one milestone at a time in file order. `HOST_LOCK` is for the
loops of one machine and is not on the board. A reply to a provisional answer that arrives while a loop waits
for a free milestone is read when it starts the next one; Telegram keeps it
for a day. When the board cannot be reached, a loop goes on with the
milestone it has and starts no new one.

## Fewer reopened tasks, and a gate that fails early

A reopened task costs two more runs, and a milestone whose tasks each passed
alone can still fail as a whole. Five settings, each off by default:

`BLOCK_SCOPE=task`: the judge prompt gains `prompts/judge-hold.md`. For each
question it passes to the owner the judge writes, under its `Judge:` line,
`Holds: <task ids>` (the open tasks that cannot be done rightly without the
answer) or `Holds: all`. When every open question names tasks and a task or a
verification is left that none of them holds, the wrapper sets `STATUS:
RUNNING` with a Log line, sends the questions not sent before, and goes on.
The held tasks are passed over by `progress.py` and by the runs (the run's
rules name them) until `qa.py` records the answer. The planning run is not
started while a held task is open, so a milestone is never called done
around a question. `Holds:` is read only for a question the judge passed: a
run cannot hold tasks by itself.

`PRE_VERIFY=<command>`: a check without a model, run by the wrapper on a
task marked done, before the verify run. It is for what needs no judgement,
such as the lint gate. Red reopens the task and the next run is the
implementer's; the log is `log/pre-verify-<task>-<sha>.log`. Green is kept
for the commit and told to the verify run, so the command does not run
twice.

`REOPEN_ESCALATE_AFTER=<n>` with `ESCALATE_MODEL` (default `PLAN_MODEL`,
must be Fable or Opus): the implementation run of a task that was reopened n
times uses that model.

`GATE_EVERY=<n>`: `LOCAL_GATE` runs after every n verified tasks, between two
runs, on a clean working tree. Red adds the task "Make the gate green: the
local gate failed on <sha> after <n> verified tasks", placed first, with the
failed make targets in its acceptance; these tasks do not count against
`CI_REOPEN_LIMIT`. Green is the green of `LOCAL_GATE_BEFORE_PR` too, so an
unchanged head is not gated again at the milestone's end.

`HOST_LOCK=<file>`: the loops of one machine name the same file. The gates
take it (`flock`), and so does everything a project starts through
`core/heavy.sh <command>`, which a project puts in front of its heaviest
suites; the runs find the file in `AUTOLOOP_HOST_LOCK`. Outside a loop, and
where `flock` is missing, `heavy.sh` just runs the command. A lock still held
after `HOST_LOCK_WAIT_S` seconds is given up on and the command runs without
it.

What the prompts of a project add to this is theirs to write: the
implementer checking its own work against the verifier's list before it marks
a task done, and a verifier that corrects a wrong word in a document itself
instead of reopening the task for it.

## The loop's figures

`metrics.py line` prints the loop's indicators over the last 24 hours
(`--hours` for another window) from `log/kickoff.log` and the commits of the
branch: tasks verified and the share that were never reopened, reopens, runs
and their hours, runs that hit the stage timeout, red gates and checks, hours
spent waiting for the owner's answers, hours down. The hourly status report
carries the line; `metrics.py json` gives the same figures to a script.

## The staging: the services while the loop runs

With `STAGING_UP` set in `autoloop.env`, the wrapper keeps the project's
services running next to the loop, so you can open what it is building
while it builds it. `STAGING_UP` is a command, run from the repository root
with `bash -c`, that starts the services or brings them up to date:
`docker compose -f compose.staging.yml up -d --build`, `make staging-up`,
or a dev server such as `PORT=$STAGING_PORT_WEB npm run dev` (in single
quotes in `autoloop.env`, so that the port is read when the command runs).
It runs when the loop starts and again after every run that made a commit,
and the staging follows the branch's head while a milestone's pull request
waits for its merge. With `STAGING_MIN_INTERVAL_S` a refresh between two runs
waits until that long after the last one, so that a rebuild does not stand
between every two runs; a loop that starts to wait (an answer, a pull
request) refreshes at once. Each name in `STAGING_SERVICES` (`web api`) gets a
free port, the first at or above `STAGING_PORT_BASE` (42000) that nothing on
the host listens on, which `STAGING_UP` finds in `STAGING_PORT_<NAME>`
(upper case, `-` as `_`): a compose file maps it with
`ports: ["${STAGING_PORT_WEB}:3000"]`. The ports are kept in
`log/staging.ports` and used again on every refresh and restart while they
stay free, so the URLs do not change under you; another loop on the host, or
your own stack on the usual ports, gets other ones.

A `STAGING_UP` that returns has detached the services (compose); one that
keeps running is the service itself and is stopped, with everything it
started, before the next `STAGING_UP` and when the loop exits. Its output
goes to `log/staging.log`. After each `STAGING_UP` the wrapper waits up to
`STAGING_READY_S` seconds (120) for every service to accept a connection on
its port, then tells you once, over Telegram, where they are:
`staging for M3 at 1a2b3c4: web http://<host>:42000, api http://<host>:42001`,
with `(not answering)` after a service that does not and
`STAGING_UP exited <n>` with the log's last line when the command failed.
Later refreshes are lines in `kickoff.log`; you hear of one only when
something changed: a service stopped answering or answers again, or
`STAGING_UP` failed. The hourly report carries the URLs with `(up)` or
`(down)` after each. `STAGING_HOST` is the host in the URLs (default: the
machine's hostname); the services must listen on all interfaces to be
reached from elsewhere, and who may reach the host is yours to decide.

`STAGING_DOWN` (`docker compose -f compose.staging.yml down`), when set, runs
when the loop exits and before the first `STAGING_UP` of a start, so that
the services of an earlier loop are gone and their ports free. Without it,
detached services outlive the loop and the next start brings them up to
date. `STAGING_KEEP=1` keeps `STAGING_DOWN` for the start only: when the loop
exits (a finished milestone list, a block nobody answered, a stop of the
service) the detached services stay up on the last commit staged, and the
next start takes them down and brings them up to date.

The staging shows the milestone branch, and the milestone branch carries
the base branch: whenever the base branch moves, the loop merges it in at
its next pass ("base branch" in the table above) and the staging follows
that merge like any other commit. A base branch that conflicts with the
milestone is told to you once; until you merge it by hand the staging shows
the milestone without it.

`STAGING_CHECK`, when set, is a command run against the staging (an
end-to-end test, a smoke script) after each `STAGING_UP` that brought it up:
in the background, from the repository root, with the same ports and its
output in `log/staging.log`. It starts once `STAGING_UP` has returned and
every service answers, so a rebuild whose old containers still answer is
not checked early; for a `STAGING_UP` that keeps running it starts after
`STAGING_READY_S`. The next `STAGING_UP` waits up to `STAGING_CHECK_S`
seconds (900) for it to finish instead of stopping it, and stops it only
past that; its result (`staging check at <sha> passed` or `failed (exit
<n>)`) is a line in `kickoff.log`, and you are told over Telegram when it
starts to fail and when it passes again. A check chained onto `STAGING_UP` with
`&&` is part of the service and is stopped by the next commit's refresh;
put it here instead.

The runs see `STAGING_PORT_<NAME>` and `STAGING_HOST` too, so a verify
prompt can send the verifier to `http://127.0.0.1:$STAGING_PORT_WEB` (the
guard lets loopback through); a dev server with hot reload shows the
implementer's edits before they are committed. `--dry-run` starts nothing.

## Reporting to Sprintly

With `SPRINTLY_URL` and `SPRINTLY_TOKEN` in `autoloop.env`, the loop mirrors itself onto a project's
"agent workstreams" board in [Sprintly](https://github.com/masein/Sprintly), where the team reads it
next to their own board. One way: the files here stay the source of truth, Sprintly is made to match
them, and nothing is read back; questions are still answered in QUESTIONS.md or over Telegram.

| In the loop's files | In Sprintly |
|---|---|
| `## M<n>: title` in MILESTONES.md, in order | a workstream: done before the current one, in progress for the current one (verification while its pull request waits), planned after it |
| a task of PROGRESS.md, `- [ ] T<id> title` | a card `M<n>.T<id>` under the current workstream: `[ ]` planned, `[~]` in progress, `[!]` in progress and marked reopened, `[x]` verification until `verified:` is filled, then done. During a task run the task it picks is in progress too, while its mark is still `[ ]` |
| `STATUS:` and what the wrapper is doing | the loop's status: running (plan, task, verify), blocked (with the open questions), waiting for merge (with the pull request), sleeping (usage limit), stopped, finished |
| the wrapper being alive | a heartbeat every `SPRINTLY_HEARTBEAT_S` seconds; Sprintly shows the loop as live, or stale once they stop |

The wrapper sends a snapshot before every run and when its status changes, and a last one when it
exits. The runs themselves send nothing (the guard keeps them off the network). Sprintly being down or
refusing the key is one line in `log/kickoff.log` and never stops the loop.

Set up: a project lead opens the project's **agent workstreams** page in Sprintly and creates the
agent key (shown once), puts the two lines it shows into `autoloop.env`, then:

```sh
python3 -I tools/autoloop/core/sprintly.py check      # which project the key speaks for
python3 -I tools/autoloop/core/sprintly.py backfill   # once: the tasks of the milestones already archived
```

`python3 -I tools/autoloop/core/sprintly.py snapshot` prints what a sync would send without sending it.

## Agent tools: guides and a code graph for every run

`AGENT_TOOLS` in `autoloop.env` names aids that every run (plan, task,
verify, judge) can call from its shell; empty, the default, means none.

| Name | What a run gets | From |
|---|---|---|
| `web-guidance` | `modern-web-guidance search "<words>"` and `retrieve "<id>"`: the web platform guides (HTML, CSS, client-side JavaScript, accessibility, performance), searched on this machine | [GoogleChrome/modern-web-guidance-src](https://github.com/GoogleChrome/modern-web-guidance-src), npm `modern-web-guidance`, Apache-2.0 (guides CC-BY-4.0) |
| `graphify` | `graphify query`, `explain`, `path`, `affected`, `god-nodes`: a graph of the repository's code (files, classes, functions, imports, calls) | [Graphify-Labs/graphify](https://github.com/Graphify-Labs/graphify), PyPI `graphifyy` with its `sql` extra, Apache-2.0 and MIT |

When the loop starts, each named tool is installed once under
`AGENT_TOOLS_DIR` (default `~/.cache/autoloop/agent-tools`, shared by the
loops of one host) at the version `WEB_GUIDANCE_VERSION` or
`GRAPHIFY_VERSION` pins (the core's defaults are releases that were at
least 14 days old when they were set); a new version is a new directory. The guides need
`npm` and Node.js 22 or newer on the PATH, graphify needs `python3` with
`venv`. Each run then gets, on top of the project's prompt and permissions:
the shims in `log/agent-tools/bin` first on its PATH, the permission to
call them (`--allowedTools`), and a paragraph that tells it to ask them
first (`--append-system-prompt`): the graph before the first search for
where something is and before a change to a function, class or module; the
guides before a screen is written, planned or verified, with the guide ids
named in the run's result, and the project's documents overruling a guide.
Every call through a shim leaves a line in `log/agent-tools-calls.log`, so
whether the runs use the tools can be read there. The code graph is brought up to date with the
working tree before every run (tree-sitter only, no model and no network;
unchanged files come from its cache, so it takes seconds) and lives in
`log/agent-tools/graph`.

Neither tool's own installer runs, and the shims pass only the commands
that read, so the project gets no `CLAUDE.md` section, no hook, no skill
directory and no `graphify-out/`; nothing is committed and no project file
changes. The guides' usage telemetry is off (`DISABLE_TELEMETRY=1` in the
shim), and no search leaves the machine. A tool that cannot be installed is
told to the owner once and left out; an update of the graph that fails (graphify
does not replace a graph by a smaller one, as after removed code) is
followed by one build from nothing, and a graph that still cannot be built,
or not within `AGENT_GRAPH_TIMEOUT_S`, leaves graphify out of that run; the loop goes on
either way, and `log/agent-tools.log` has the output. The guard hook reads
a query like any command: one that names `curl` or `ssh` as a word is
blocked as a network command, and the run words it differently.

## Setting up on a new machine or account

1. Clone the project with `--recurse-submodules`; install the project's
   tool chain, the Claude Code CLI and the GitHub CLI. Run `claude` once
   interactively and log in with the account that will pay; run
   `gh auth login` and `gh auth setup-git` so the loop can push branches and
   open pull requests.
2. The project's bootstrap (its README says).
3. `cp tools/autoloop/core/autoloop.env.example tools/autoloop/autoloop.env`
   (or the project's example) and fill the Telegram token and chat id. One
   bot per loop: two loops polling the same token consume each other's
   answers. `STAGING_UP` and `STAGING_SERVICES` keep the project's services
   reachable while the loop runs ("The staging" above).
4. Dry run: `tools/autoloop/kickoff.sh --dry-run`; one stage:
   `tools/autoloop/kickoff.sh --once`; the next stage without running it:
   `tools/autoloop/kickoff.sh --print-stage`.
5. Start it as a system service (Linux with systemd; the script takes root
   rights only for the unit files, through `sudo` unless already root):

```bash
tools/autoloop/core/service/install.sh install
```

   This renders `service/autoloop.service.in`,
   `service/autoloop-status.service.in` and `service/autoloop-status.timer.in`
   with the loop's name (`AUTOLOOP_NAME` in `autoloop.env`, default
   `autoloop-<repository directory>`), your user, home, the repository path,
   the core checkout and the `claude` and `node` directories, installs them as
   `<name>.service`, `<name>-status.service` and the hourly
   `<name>-status.timer`, enables both at boot and (re)starts them. Several
   loops on one host each take their own name and their own Telegram bot;
   the installer refuses a name whose unit already belongs to another
   checkout. The loop restarts on a crash after ten minutes, but not after
   the exits that need a human (milestone done, blocked without an answer
   path, setup error, usage cap, iteration cap): start it again with
   `systemctl start <name>` once you have acted. Follow it with
   `journalctl -u <name> -f` and `tools/autoloop/log/kickoff.log`.
   `install.sh disable` stops both units and keeps them; `install.sh
   uninstall` removes them. Without systemd, the detached form still works:
   `nohup tools/autoloop/kickoff.sh >> tools/autoloop/log/nohup.log 2>&1 &`
   plus the cron line `0 * * * * /path/to/repo/tools/autoloop/telegram.sh status`.

## Permissions

The project's `.claude/settings.json` allows its commands and denies force
pushes, history rewrites and keys on the command line. The wrapper passes
`--permission-mode acceptEdits`, so file edits inside the repository need no
prompt and any Bash command outside the allowlist is refused; the run sees
the refusal and blocks. `hooks/guard.sh` runs before every Bash call and
blocks non-loopback network tools (loopback, Docker names, Telegram, GitHub
and the package registries pass), provider keys on the command line, `sudo`,
`git add -A`, force pushes and tree rewrites regardless of the allowlist; a
project's `hooks/rules.sh` adds its own lines, with `cmd` and `block` already
defined.

## Files

| File | Role |
|---|---|
| `kickoff.sh` | the loop: settings, stage choice, invocation, the judge, usage-limit wait, no-progress guard, branch; sources `lib/` |
| `lib/milestone.sh`, `lib/board.sh`, `lib/pr.sh`, `lib/dependabot.sh`, `lib/staging.sh`, `lib/agent_tools.sh` | the milestone's files and pull request; the claim on a milestone when several loops share a project; the checks of the pull request and the fix task; Dependabot's pull requests; the staging; the agent tools |
| `telegram.sh` | `send <text>`, `status`, `status-text`, `photo`, `video`, `file`; silent no-op without a token |
| `qa.py` | `list` the open questions, `send` them, `wait` for answers over Telegram (or `--from-file` in tests), `judged` and `judge-log` for the judge's bookkeeping, `provisional`, `poll` and `carry` for provisional answers, `holds` for the tasks the open questions hold |
| `add_task.py` | writes a task of the wrapper's own into PROGRESS.md: a red Dependabot pull request, an overruled provisional answer |
| `ci_task.py` | writes the "Make CI green" task into PROGRESS.md when a pull request check fails, and the "Make the gate green" task of a red gate during the milestone; its acceptance is `CI_FIX_ACCEPTANCE` and then the innermost failed make target of each failed job |
| `progress.py` | reads PROGRESS.md for the wrapper and the status report: a header field, the task counts, the next stage, a task field outside a task, the next task's id and model, the tasks verified; passes over held tasks; reopens a task for the wrapper |
| `metrics.py` | the loop's indicators over the last hours, from `log/kickoff.log` and the branch's commits: `line` for the status report, `json` |
| `board.py` | the board of several loops (`BOARD_BRANCH`): `take` a milestone, `watch` the claims, `beat`, and for the owner `list` and `release` |
| `merge_added.py` | merges DECISIONS.md and HISTORY.md when two milestones added lines at the same place; refuses any other conflict |
| `heavy.sh` | runs a command under the lock the loops of one machine share (`AUTOLOOP_HOST_LOCK`); without a lock it just runs it |
| `prompts/run.md` | what every run is told on top of its prompt: work in the foreground; a project's `prompts/run.md` replaces it |
| `prompts/rules.md` | the rules of every project, told to every run after `prompts/run.md`: cheap checks first, argue a worse idea before building it; always the core's |
| `prompts/judge-hold.md` | appended to the judge's prompt with `BLOCK_SCOPE=task`: which tasks a question it passes holds; a project's file of that name replaces it |
| `sprintly.py` | reports the loop to Sprintly, one way: `sync` (the roadmap, the current milestone's tasks, the open questions, the loop's status), `heartbeat` and `beat` (still running), `stopped`, `backfill` (the archived milestones' tasks, once), `check` and `snapshot` (print, send nothing); does nothing without `SPRINTLY_URL` and `SPRINTLY_TOKEN` |
| `result.py` | reads a run's JSON result file for the wrapper: its text, the one-line reason, the outcome (ok, usage limit with the reset time, not logged in, error) and a triage run's verdict |
| `prompts/judge.md` | the judge's prompt; a project's `prompts/judge.md` replaces it |
| `prompts/judge-provisional.md` | appended to the judge's prompt with `ANSWER_MODE=provisional`; a project's file of that name replaces it |
| `prompts/dependabot.md` | the judge's prompt for a red pull request of Dependabot; a project's `prompts/dependabot.md` replaces it |
| `hooks/guard.sh` | PreToolUse guard for Bash; sources the project's `hooks/rules.sh` |
| `autoloop.env.example` | every setting with its default |
| `service/` | systemd unit templates, the hourly status timer and `install.sh` (install, disable, uninstall, status) |
| `tests/` | the wrapper's tests: `python3 -I -m unittest discover -s tools/autoloop/core/tests` (git, Linux bash and a fake claude; no network) |
| `Makefile`, `pyproject.toml`, `.github/workflows/test.yml` | the core's own checks: `make lint` (shellcheck, ruff), `make test`, `make test-docker` (the suite in a Linux container, for a Mac); CI runs lint and the suite on every push |

## What the human does

Answer the questions the judge passed on, in the chat, as `Q1 <answer>` or
with the "Accept proposed" button;
the wrapper records them and resumes (answering in the files by hand still
works, with a restart). Read the judge's answers in the hourly report or in
`QUESTIONS.md` and overrule one by editing its `Answer:` line and the
DECISIONS.md row. Review and merge each milestone's pull request on GitHub:
the loop opens it when the milestone is done, watches its checks (a
cancelled check that another run of the same commit replaced, as a workflow
with one concurrency group per branch produces, is not counted; a red
check means the milestone is not done: the loop reopens it with a fix task
and pushes again; it never asks for a merge while CI is red) and waits for
the merge, then starts the next milestone by itself; closing the pull
request unmerged stops the loop. With the settings of "Waiting less" the
loop merges a green milestone itself and goes ahead on the proposals the
judge calls cheap to undo: what is left to the human is to confirm or
overrule those, and to answer the questions the judge holds back. Dependabot's pull requests are the loop's
too: one whose checks are green is merged for you (`DEPENDABOT_MERGE`,
squash by default; `report` leaves the merge to you, `ignore` leaves them
all alone) and the base branch is merged into the milestone branch, as it
is after anything else that lands on it; one
whose check is red goes to the judge first, which has a flaky check run
again once and tells you, with its reason, about an update that breaks the
build or that it cannot call; that one, one the loop could not merge (a
required review, a forbidden merge method) and a base branch that no longer
merges cleanly are told to you once and left alone. Open the staging's URLs
from the Telegram message or the hourly report to see what the loop has built
so far; they stay the same while it runs. Keep `MILESTONES.md` honest when the plan
changes. The loop's prompts do not push; the wrapper pushes the milestone
branch when the milestone is done, and again when the base branch was
merged into it while its pull request waits.

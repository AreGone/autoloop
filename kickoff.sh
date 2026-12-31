#!/usr/bin/env bash
#
# Autonomous development loop: plan -> one task -> verify, repeated, with
# PROGRESS.md as the state the runs share and git commits as checkpoints.
# A blocked loop first asks the judge run (a strong model) to answer the open
# questions from the project's documents; what it cannot answer goes to the
# owner over Telegram. With ANSWER_MODE=provisional the loop does not wait on a question the judge
# calls safe to go ahead on: it takes the question's own proposal as a provisional answer, which the
# owner confirms or overrules later. Dependabot's pull requests on the base branch are looked
# at between runs: a green one is merged and brought into the milestone branch,
# a red one is triaged by the judge (flaky: its failed jobs run again once;
# broken or unclear: told to the owner with the judge's reason, or with DEPENDABOT_RED=task made a
# task of the milestone, so the loop finds the cause and makes the update pass). With
# STAGING_UP set, the project's services run next to the loop on free ports
# (a staging), started with the loop and brought up to date after every
# commit, so that the owner can open what it builds. With SPRINTLY_URL and
# SPRINTLY_TOKEN set, the loop reports to Sprintly: the roadmap and the tasks
# after every run, a heartbeat in between, and its last word when it exits.
#
# This file is the shared core (https://github.com/AreGone/autoloop), checked
# out as a submodule under the project's autoloop directory, by default
# tools/autoloop/core. The project directory (the parent of this checkout)
# holds the prompts, autoloop.env, log/ and archive/; nothing is written here.
# The parts that do not choose stages live in lib/ next to this file and are
# sourced from it: the milestone's files and pull request (milestone.sh), the
# claim on a milestone when several loops share a project (board.sh), the
# checks of a pull request (pr.sh), Dependabot's pull requests (dependabot.sh),
# the staging (staging.sh) and the aids a run can call (agent_tools.sh); progress.py reads PROGRESS.md and result.py
# a run's result file for all of them; sprintly.py reports to Sprintly.
#
# A run works in the foreground only: the tools that wait in the background are withheld and every run gets
# prompts/run.md, since nothing wakes a run that ended its turn to wait. With BLOCK_SCOPE=task a question the
# judge passes to the owner holds only the tasks its "Holds:" line names and the loop goes on with the others.
# PRE_VERIFY is a command the wrapper runs itself on a task marked done, before the verify run is spent on it;
# REOPEN_ESCALATE_AFTER moves a task that was reopened that often to ESCALATE_MODEL; GATE_EVERY runs LOCAL_GATE
# after that many verified tasks, so that what would fail at the milestone's end fails while its cause is fresh.
# HOST_LOCK is a file the gates (and what a project starts through core/heavy.sh) lock, so that two loops on
# one machine do not run their heavy suites at once.
#
# Usage: core/kickoff.sh [--once] [--dry-run] [--print-stage]
#   --once         run a single stage and exit (for testing the wrapper)
#   --dry-run      print the stage and the claude command, run nothing
#   --print-stage  print the next stage (plan, task, verify, blocked, held, stopped, bad_progress, ...) and exit
#
# Configuration: <project autoloop dir>/autoloop.env (copy autoloop.env.example;
# git-ignored). Exit codes: 0 milestone done or iteration cap reached (MAX_ITERATIONS stages in a row
# without a task verified; the cap leaves STATUS STOPPED, which the next start sets back to RUNNING),
# 2 blocked with no answer path (question in QUESTIONS.md, Telegram not
# configured or no answer within ANSWER_WAIT_S), 3 setup error,
# 4 usage limit wait longer than LIMIT_NOTIFY_HOURS.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly HERE
readonly AUTOLOOP_DIR="${AUTOLOOP_DIR:-$(cd "${HERE}/.." && pwd)}"
readonly REPO_ROOT="${AUTOLOOP_REPO:-$(git -C "${AUTOLOOP_DIR}" rev-parse --show-toplevel)}"
readonly AUTOLOOP_REL="${AUTOLOOP_DIR#"${REPO_ROOT}"/}"
readonly ENV_FILE="${AUTOLOOP_DIR}/autoloop.env"
readonly LOG_DIR="${AUTOLOOP_DIR}/log"
readonly PROGRESS="${REPO_ROOT}/PROGRESS.md"
readonly QUESTIONS="${REPO_ROOT}/QUESTIONS.md"
readonly ARCHIVE_ROOT="${AUTOLOOP_DIR}/archive"

if [[ -f "${ENV_FILE}" ]]; then
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
fi

readonly PLAN_MODEL="${PLAN_MODEL:-opus}"
readonly TASK_MODEL="${TASK_MODEL:-sonnet}"
readonly VERIFY_MODEL="${VERIFY_MODEL:-opus}"
readonly JUDGE_MODEL="${JUDGE_MODEL:-opus}"
readonly PLAN_MAX_TURNS="${PLAN_MAX_TURNS:-60}"
readonly TASK_MAX_TURNS="${TASK_MAX_TURNS:-80}"
readonly VERIFY_MAX_TURNS="${VERIFY_MAX_TURNS:-40}"
readonly JUDGE_MAX_TURNS="${JUDGE_MAX_TURNS:-40}"
readonly STAGE_TIMEOUT_S="${STAGE_TIMEOUT_S:-5400}"
readonly MAX_ITERATIONS="${MAX_ITERATIONS:-200}"
readonly NO_PROGRESS_LIMIT="${NO_PROGRESS_LIMIT:-3}"
readonly NO_COMMIT_LIMIT="${NO_COMMIT_LIMIT:-$(( NO_PROGRESS_LIMIT * 2 ))}"
# Runs in a row that may break PROGRESS.md (a task field outside a task) and have it restored and retried.
readonly PROGRESS_REPAIR_LIMIT="${PROGRESS_REPAIR_LIMIT:-2}"
readonly LIMIT_SLEEP_DEFAULT_S="${LIMIT_SLEEP_DEFAULT_S:-1800}"
readonly LIMIT_SLEEP_MAX_S="${LIMIT_SLEEP_MAX_S:-10800}"
readonly LIMIT_NOTIFY_HOURS="${LIMIT_NOTIFY_HOURS:-6}"
readonly ANSWER_WAIT_S="${ANSWER_WAIT_S:-604800}"
# wait: a question the judge passes to the owner blocks the loop until it is answered. provisional: one
# the judge marks "proceed as proposed" is answered with its own proposal and the loop goes on; the owner
# confirms or overrules it later, and an overruling becomes a task.
readonly ANSWER_MODE="${ANSWER_MODE:-wait}"
# wait: the milestone's pull request is merged by a person. squash, merge or rebase: the loop merges it
# with that method once its checks are green and starts the next milestone.
readonly MILESTONE_MERGE="${MILESTONE_MERGE:-wait}"
# 1: LOCAL_GATE runs on the finished milestone before its pull request is opened; red reopens the
# milestone with a fix task, as a red check would, without the round trip through CI.
readonly LOCAL_GATE_BEFORE_PR="${LOCAL_GATE_BEFORE_PR:-0}"
# loop: a question the judge passes to the owner stops the loop until it is answered. task: it holds only the
# tasks its "Holds:" line names (the judge writes it, prompts/judge-hold.md); the loop goes on with the others.
readonly BLOCK_SCOPE="${BLOCK_SCOPE:-loop}"
# The tools a run does not get: subagents, and everything that waits in the background for a later turn.
readonly RUN_DISALLOWED_TOOLS="${RUN_DISALLOWED_TOOLS:-Agent,Workflow,Monitor,ScheduleWakeup,CronCreate,RemoteTrigger}"
# A command (bash -c, from the repository root) the wrapper runs on a task marked done before the verify run:
# red reopens the task with the output's last lines, without a verify run, at most PRE_VERIFY_LIMIT times a task.
readonly PRE_VERIFY="${PRE_VERIFY:-}"
readonly PRE_VERIFY_TIMEOUT_S="${PRE_VERIFY_TIMEOUT_S:-1800}"
readonly PRE_VERIFY_LIMIT="${PRE_VERIFY_LIMIT:-2}"
# A task reopened this many times is implemented by ESCALATE_MODEL from then on; 0: never.
readonly REOPEN_ESCALATE_AFTER="${REOPEN_ESCALATE_AFTER:-0}"
readonly ESCALATE_MODEL="${ESCALATE_MODEL:-${PLAN_MODEL}}"
# LOCAL_GATE also runs after every GATE_EVERY verified tasks of a milestone; red adds a fix task; 0: only at the end.
readonly GATE_EVERY="${GATE_EVERY:-0}"
# A lock file shared by the loops of one machine: the gates, and what a project starts through core/heavy.sh,
# run one at a time (flock), each waiting up to HOST_LOCK_WAIT_S for the lock and then running without it.
readonly HOST_LOCK="${HOST_LOCK:-}"
readonly HOST_LOCK_WAIT_S="${HOST_LOCK_WAIT_S:-1800}"
readonly MERGE_POLL_S="${MERGE_POLL_S:-600}"
readonly CHECK_POLL_S="${CHECK_POLL_S:-120}"
readonly CI_REOPEN_LIMIT="${CI_REOPEN_LIMIT:-3}"
# How long a red check's run is waited for before its log is saved: gh has a run's log only when all its jobs ended.
readonly CI_LOG_WAIT_S="${CI_LOG_WAIT_S:-3600}"
readonly CI_FIX_ACCEPTANCE="${CI_FIX_ACCEPTANCE:-tools/lint/lint.sh}"
# Run in place of CI when GitHub refuses to start the jobs for billing (bash -c, from the repository root).
readonly LOCAL_GATE="${LOCAL_GATE:-${CI_FIX_ACCEPTANCE}}"
readonly LOCAL_GATE_TIMEOUT_S="${LOCAL_GATE_TIMEOUT_S:-7200}"
readonly DEPENDABOT_MERGE="${DEPENDABOT_MERGE:-squash}"
# Who looks at a red Dependabot pull request first: judge (a judge run triages it) or off (the owner is told).
readonly DEPENDABOT_TRIAGE="${DEPENDABOT_TRIAGE:-judge}"
# What becomes of a red one that running again does not help: report (the owner is told) or task (a task
# of the current milestone: a run finds the cause and makes the update pass on the milestone branch).
readonly DEPENDABOT_RED="${DEPENDABOT_RED:-report}"
# A command (bash -c, in a checkout of the pull request's head) that brings what the project keeps in step with
# its dependency files up to date: paired pins, the documents that state a version. What it changes is
# committed and pushed to Dependabot's branch, once per head commit, before anybody judges the red check.
readonly DEPENDABOT_FIX="${DEPENDABOT_FIX:-}"
# The project's services while the loop runs (a staging the owner can open): STAGING_UP starts them
# or brings them up to date with STAGING_PORT_<NAME> set to a free port for every name in
# STAGING_SERVICES; empty means no staging. STAGING_DOWN stops them when the loop exits.
# STAGING_CHECK runs against them after each STAGING_UP that brought them up, in the background; the
# next STAGING_UP waits up to STAGING_CHECK_S seconds for it to finish instead of stopping it.
readonly STAGING_UP="${STAGING_UP:-}"
readonly STAGING_CHECK="${STAGING_CHECK:-}"
readonly STAGING_CHECK_S="${STAGING_CHECK_S:-900}"
readonly STAGING_DOWN="${STAGING_DOWN:-}"
readonly STAGING_KEEP="${STAGING_KEEP:-0}"
readonly STAGING_SERVICES="${STAGING_SERVICES:-}"
readonly STAGING_PORT_BASE="${STAGING_PORT_BASE:-42000}"
readonly STAGING_HOST="${STAGING_HOST:-$(hostname 2>/dev/null || echo localhost)}"
readonly STAGING_READY_S="${STAGING_READY_S:-120}"
# Between two runs the staging is brought up to date at most this often (seconds; 0: after every commit).
# A loop that starts to wait (an answer, a pull request) brings it up to date at once.
readonly STAGING_MIN_INTERVAL_S="${STAGING_MIN_INTERVAL_S:-0}"
readonly PR_BODY_MAX_CHARS="${PR_BODY_MAX_CHARS:-60000}"
readonly GIT_REMOTE="${GIT_REMOTE:-origin}"
readonly BASE_BRANCH="${BASE_BRANCH:-main}"
# Several loops on one project: the branch of GIT_REMOTE on which they claim milestones (lib/board.sh, board.py);
# empty: this loop is the only one. LOOP_NAME is how the board and the messages call it; a claim nobody refreshed
# for BOARD_STALE_H hours is told to the owner; each loop refreshes its own every BOARD_BEAT_S seconds.
readonly BOARD_BRANCH="${BOARD_BRANCH:-}"
readonly LOOP_NAME="${LOOP_NAME:-$(hostname 2>/dev/null || echo loop)}"
readonly BOARD_STALE_H="${BOARD_STALE_H:-6}"
readonly BOARD_BEAT_S="${BOARD_BEAT_S:-3600}"
readonly PERMISSION_MODE="${PERMISSION_MODE:-acceptEdits}"
# Aids every run can call from its shell (lib/agent_tools.sh), words: web-guidance (the web platform
# guides of GoogleChrome/modern-web-guidance) and graphify (a graph of the repository's code); empty
# means none. Each is installed once under AGENT_TOOLS_DIR at the version pinned here.
readonly AGENT_TOOLS="${AGENT_TOOLS:-}"
readonly AGENT_TOOLS_DIR="${AGENT_TOOLS_DIR:-${XDG_CACHE_HOME:-${HOME}/.cache}/autoloop/agent-tools}"
readonly WEB_GUIDANCE_VERSION="${WEB_GUIDANCE_VERSION:-1.0.1}"
readonly GRAPHIFY_VERSION="${GRAPHIFY_VERSION:-0.9.111}"
readonly AGENT_GRAPH_TIMEOUT_S="${AGENT_GRAPH_TIMEOUT_S:-600}"
readonly CLAUDE_BIN="${CLAUDE_BIN:-claude}"

once=0
dry_run=0
print_stage=0
for arg in "$@"; do
  case "${arg}" in
    --once) once=1 ;;
    --dry-run) dry_run=1 ;;
    --print-stage) print_stage=1 ;;
    *) echo "unknown argument: ${arg}" >&2; exit 3 ;;
  esac
done

mkdir -p "${LOG_DIR}"
readonly RUN_LOG="${LOG_DIR}/kickoff.log"
readonly JUDGE_LOG="${LOG_DIR}/judge.log"
# The staging's ports ("<name> <port>" lines), the output of STAGING_UP and STAGING_DOWN, and the
# pid (with its start time) of a STAGING_UP that keeps running and of a STAGING_CHECK that runs.
readonly STAGING_PORTS="${LOG_DIR}/staging.ports"
readonly STAGING_LOG="${LOG_DIR}/staging.log"
readonly STAGING_PID="${LOG_DIR}/staging.pid"
readonly STAGING_CHECK_PID="${LOG_DIR}/staging-check.pid"
# The agent tools' shims (put first on a run's PATH), the code graph, the output of installs and builds,
# and one line per call a run made through a shim.
readonly AGENT_TOOLS_BIN="${LOG_DIR}/agent-tools/bin"
readonly AGENT_GRAPH_DIR="${LOG_DIR}/agent-tools/graph"
readonly AGENT_TOOLS_LOG="${LOG_DIR}/agent-tools.log"
readonly AGENT_TOOLS_CALLS="${LOG_DIR}/agent-tools-calls.log"

# The parts of the loop that do not choose stages, sourced from this checkout: they use the settings
# above and the functions below (log, notify, progress_field, prompt_file, invoke).
# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/milestone.sh
source "${HERE}/lib/milestone.sh"
# shellcheck source=lib/board.sh
source "${HERE}/lib/board.sh"
# shellcheck source=lib/pr.sh
source "${HERE}/lib/pr.sh"
# shellcheck source=lib/dependabot.sh
source "${HERE}/lib/dependabot.sh"
# shellcheck source=lib/staging.sh
source "${HERE}/lib/staging.sh"
# shellcheck source=lib/agent_tools.sh
source "${HERE}/lib/agent_tools.sh"

#######################################
# Log a line with a UTC timestamp to stdout and the run log.
# Arguments:
#   The message.
#######################################
log() {
  local line
  line="$(date -u +%Y-%m-%dT%H:%M:%SZ) $*"
  echo "${line}"
  echo "${line}" >> "${RUN_LOG}"
}

#######################################
# Send a Telegram message if the token is configured; never fails the loop.
# Arguments:
#   The message text.
#######################################
notify() {
  "${HERE}/telegram.sh" send "$*" || log "telegram: send failed (ignored)"
}

#######################################
# Report to Sprintly (sprintly.py: sync, heartbeat, stopped); it does nothing without SPRINTLY_URL and
# SPRINTLY_TOKEN. Never fails the loop: a refused or unreachable Sprintly is one line in the log.
# Arguments:
#   The sprintly.py command and its arguments.
#######################################
sprintly() {
  (( dry_run )) && return 0
  python3 -I "${HERE}/sprintly.py" "$@" < /dev/null >> "${RUN_LOG}" 2>&1 \
    || log "sprintly: $1 failed (ignored); the reason is in ${AUTOLOOP_REL}/log/kickoff.log"
}

#######################################
# When Sprintly is configured: a heartbeat every SPRINTLY_HEARTBEAT_S seconds for as long as this
# process lives, from a background process of its own, so that a long run or a long wait still
# reads as "live". It writes to the run log only and ends with the loop.
#######################################
sprintly_start() {
  (( dry_run )) && return 0
  python3 -I "${HERE}/sprintly.py" beat --pid $$ < /dev/null >> "${RUN_LOG}" 2>&1 &
  sprintly_beat_pid=$!
}

#######################################
# At exit: the heartbeats stop, Sprintly hears the loop's last word (stopped, or finished after the
# last milestone), and the staging, when the loop started one, is stopped. The exit code stays.
#######################################
loop_exit() {
  if [[ -n "${sprintly_beat_pid:-}" ]]; then
    kill "${sprintly_beat_pid}" 2>/dev/null || true
    wait "${sprintly_beat_pid}" 2>/dev/null || true
    sprintly stopped
  fi
  if [[ -n "${board_beat_pid:-}" ]]; then
    kill "${board_beat_pid}" 2>/dev/null || true
    wait "${board_beat_pid}" 2>/dev/null || true
  fi
  if [[ -n "${STAGING_UP}" ]] && ! (( dry_run )); then
    staging_stop
  fi
}

#######################################
# The prompt file of a run: the project's prompts/<name>.md when it exists, else the core's.
# Arguments:
#   The run name (plan, task, verify, judge, dependabot).
#######################################
prompt_file() {
  if [[ -f "${AUTOLOOP_DIR}/prompts/$1.md" ]]; then
    echo "${AUTOLOOP_DIR}/prompts/$1.md"
  elif [[ -f "${HERE}/prompts/$1.md" ]]; then
    echo "${HERE}/prompts/$1.md"
  else
    echo "no prompt for the $1 run: write ${AUTOLOOP_REL}/prompts/$1.md" >&2
    exit 3
  fi
}

#######################################
# Read a header field of PROGRESS.md (STATUS, MILESTONE), through progress.py like every other reading of it.
# Arguments:
#   The field name.
#######################################
progress_field() {
  python3 -I "${HERE}/progress.py" "${PROGRESS}" field "$1"
}

#######################################
# Why a run ended, in one line: the result text of its result file (result.py) with whitespace joined,
# cut to RUN_REASON_CHARS characters. Says so when the file is missing or carries no result.
# Arguments:
#   The result file (may be empty).
#######################################
run_reason() {
  python3 -I "${HERE}/result.py" reason "$1" "${RUN_REASON_CHARS:-700}"
}

#######################################
# Find a task field outside a task: before any task, or repeated within one (a lost task heading).
# Outputs:
#   The first orphan's line number and first 60 characters; nothing when there is none.
#######################################
orphan_field() {
  python3 -I "${HERE}/progress.py" "${PROGRESS}" orphan
}

#######################################
# Undo a run's damage to PROGRESS.md: put back the version of the commit before the run and commit it,
# so the same stage runs again. The run's other commits (code, tests) stay; history is not rewritten.
# Arguments:
#   The stage that ran, the commit before it.
# Returns:
#   0 when PROGRESS.md was restored, 1 when it could not be.
#######################################
repair_progress() {
  local stage="$1" before="$2" found
  found="$(orphan_field)"
  git show "${before}:PROGRESS.md" > "${PROGRESS}.restore" 2>/dev/null || { rm -f "${PROGRESS}.restore"; return 1; }
  mv "${PROGRESS}.restore" "${PROGRESS}"
  if ! git diff --quiet -- PROGRESS.md; then
    git add PROGRESS.md \
      && git commit -q -m "autoloop: restore PROGRESS.md, the ${stage} run left a task field outside a task" \
      || return 1
  fi
  log "the ${stage} run left a task field outside a task (${found}); PROGRESS.md restored from ${before:0:7}, ${stage} runs again"
  notify "autoloop: the ${stage} run broke PROGRESS.md (line ${found}); restored it and running ${stage} again."
}

#######################################
# Decide the next stage from PROGRESS.md: plan, task, verify, or a terminal state (progress.py).
# Outputs:
#   One word on stdout.
#######################################
next_stage() {
  python3 -I "${HERE}/progress.py" "${PROGRESS}" stage --held "$(held_tasks)"
}

#######################################
# With BLOCK_SCOPE=task: the tasks the open questions hold (qa.py holds), which no run picks until the owner
# has answered.
# Outputs:
#   The task ids on one line; nothing when no task is held.
#######################################
held_tasks() {
  [[ "${BLOCK_SCOPE}" == "task" ]] || return 0
  python3 -I "${HERE}/qa.py" holds 2>/dev/null || true
}

#######################################
# The model for the next task run: the task the implementer will pick (first [~], else first [!],
# else first [ ]) may carry a "model:" line set by the planner (MILESTONES.md "Task format");
# otherwise TASK_MODEL.
# Outputs:
#   The model alias on stdout.
#######################################
task_model() {
  local picked held task_id reopens
  held="$(held_tasks)"
  picked="$(python3 -I "${HERE}/progress.py" "${PROGRESS}" task-model --held "${held}")"
  if [[ -z "${picked}" ]] && (( REOPEN_ESCALATE_AFTER > 0 )); then
    task_id="$(python3 -I "${HERE}/progress.py" "${PROGRESS}" task-id --held "${held}")"
    if [[ -n "${task_id}" ]]; then
      reopens="$(git log --format=%s -E --grep="^Reopen ${task_id//./\\.}:" 2>/dev/null | wc -l)"
      if (( reopens >= REOPEN_ESCALATE_AFTER )); then
        log "${task_id} was reopened ${reopens} times: this run uses ${ESCALATE_MODEL}" >&2
        picked="${ESCALATE_MODEL}"
      fi
    fi
  fi
  echo "${picked:-${TASK_MODEL}}"
}

#######################################
# What every run is told on top of its prompt (--append-system-prompt): prompts/run.md (the project's, else
# the core's: work in the foreground), the core's prompts/rules.md (the rules of every project: cheap checks
# first, argue a worse idea; no project file replaces it), the tasks held for an open question, and for a
# verify run that the wrapper's own check passed on this commit.
# Arguments:
#   The stage name.
#######################################
run_rules() {
  local stage="$1" held
  sed "s/@STAGE_MINUTES@/$(( STAGE_TIMEOUT_S / 60 ))/g" "$(prompt_file run)"
  printf '\n'
  cat "${HERE}/prompts/rules.md"
  held="$(held_tasks)"
  if [[ -n "${held}" ]]; then
    printf '\nHeld tasks. These tasks of PROGRESS.md wait for the owner'"'"'s answer to an open question of QUESTIONS.md: %s. Do not pick, continue, verify or change them in this run, whatever their mark, and do not build on an answer nobody gave: take the next task the order above gives after them. An open question that holds tasks is no reason to set STATUS: BLOCKED again.\n' "${held}"
  fi
  if [[ "${stage}" == "verify" && -n "${PRE_VERIFY}" && "$(cat "${LOG_DIR}/pre-verify-green" 2>/dev/null)" == "$(git rev-parse HEAD)" ]]; then
    printf '\nThe wrapper ran `%s` on this commit just before this run and it passed. Do not run it again unless a file changed since.\n' "${PRE_VERIFY}"
  fi
}

#######################################
# The wrapper's own check of a task marked done, before a verify run is spent on it (PRE_VERIFY): a command
# without a model, such as the lint gate. Green is remembered for the commit. Red reopens the task ([!], the
# output's last lines as its notes), committed, so the next run is the implementer's; after PRE_VERIFY_LIMIT
# reds of one task the verify run judges it instead.
# Returns:
#   0 the verify run goes ahead, 1 the task was reopened.
#######################################
pre_verify() {
  local head task_id file rc=0 reds tail_text
  [[ -n "${PRE_VERIFY}" ]] || return 0
  head="$(git rev-parse HEAD)"
  [[ "$(cat "${LOG_DIR}/pre-verify-green" 2>/dev/null)" != "${head}" ]] || return 0
  task_id="$(python3 -I "${HERE}/progress.py" "${PROGRESS}" verify-id --held "$(held_tasks)")"
  [[ -n "${task_id}" ]] || return 0
  reds="$(grep -cxF "${task_id}" "${LOG_DIR}/pre-verify-red" 2>/dev/null || true)"
  if (( ${reds:-0} >= PRE_VERIFY_LIMIT )); then
    return 0
  fi
  file="${LOG_DIR}/pre-verify-${task_id}-${head:0:7}.log"
  # In a subshell, under the host's lock when there is one: the wrapper's own directory does not move.
  ( echo "# pre-verify: ${PRE_VERIFY}"
    cd "${REPO_ROOT}" && AUTOLOOP_HOST_LOCK="${HOST_LOCK}" AUTOLOOP_HOST_LOCK_WAIT_S="${HOST_LOCK_WAIT_S}" \
      timeout "${PRE_VERIFY_TIMEOUT_S}" bash -c "${PRE_VERIFY}" ) > "${file}" 2>&1 < /dev/null || rc=$?
  if (( rc == 0 )); then
    echo "${head}" > "${LOG_DIR}/pre-verify-green"
    log "pre-verify green on ${task_id} at ${head:0:7}"
    return 0
  fi
  echo "${task_id}" >> "${LOG_DIR}/pre-verify-red"
  tail_text="$(grep -v '^[[:space:]]*$' "${file}" | tail -6 | cut -c1-240 | paste -sd'|' - | sed 's/|/ | /g')"
  if ! python3 -I "${HERE}/progress.py" "${PROGRESS}" reopen "${task_id}" \
    "wrapper: \`${PRE_VERIFY}\` failed (exit ${rc}) on ${head:0:7} after the task was marked done, so no verify run was spent. Run it, fix what it reports and mark the task done again; keep what the notes said before in the Log if it still matters. Its output is ${AUTOLOOP_REL}/log/$(basename "${file}"); the last lines: ${tail_text}"; then
    log "pre-verify red on ${task_id} at ${head:0:7}, but the task could not be reopened; the verify run judges it"
    return 0
  fi
  git add PROGRESS.md && git commit -q -m "Reopen ${task_id}: the wrapper's check failed before the verify run" || true
  log "pre-verify red on ${task_id} at ${head:0:7} (exit ${rc}); reopened without a verify run (${file})"
  return 1
}

#######################################
# Run one claude invocation and classify its outcome.
# Arguments:
#   stage name, model, prompt file, max turns.
# Returns:
#   0 ok, 75 usage limit (sets LIMIT_RESET_EPOCH when known), 1 other error.
#######################################
invoke() {
  local stage="$1" model="$2" prompt_file="$3" max_turns="$4"
  local stamp out_file prompt
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  out_file="${LOG_DIR}/${stamp}-${stage}.json"
  prompt="$(cat "${prompt_file}")"
  # No subagents: they run in the background, and a run that ends its turn to wait for one never hears back.
  # No subagents and no tool that waits in the background: a run that ends its turn to wait never hears back.
  local -a cmd=("${CLAUDE_BIN}" -p "${prompt}" --model "${model}" --max-turns "${max_turns}"
    --disallowedTools "${RUN_DISALLOWED_TOOLS}")
  local run_path="${PATH}" rules
  rules="$(run_rules "${stage}")"
  if ! (( dry_run )); then
    agent_tools_args
    if (( ${#AGENT_TOOL_ARGS[@]} )); then
      # --allowedTools <tools> --append-system-prompt <text>: the text joins the run's rules in one argument.
      cmd+=("${AGENT_TOOL_ARGS[0]}" "${AGENT_TOOL_ARGS[1]}")
      rules+=$'\n\n'"${AGENT_TOOL_ARGS[3]}"
      run_path="${AGENT_TOOLS_BIN}:${PATH}"
    fi
  fi
  cmd+=(--append-system-prompt "${rules}" --output-format json --permission-mode "${PERMISSION_MODE}")
  if (( dry_run )); then
    log "dry-run ${stage}: ${cmd[*]:0:1} -p <${prompt_file}> --model ${model} --max-turns ${max_turns}"
    return 0
  fi
  log "stage ${stage} (${model}, max ${max_turns} turns) -> ${out_file}"
  # A run may keep one command in the foreground for as long as the stage lasts (Claude Code's Bash tool stops at
  # ten minutes otherwise), so a long suite need not go to the background, where a run that ends its turn to wait
  # for it sits idle until the stage timeout.
  export BASH_MAX_TIMEOUT_MS="${BASH_MAX_TIMEOUT_MS:-$(( STAGE_TIMEOUT_S * 1000 ))}"
  # The Bash tool starts nothing in the background and moves no long command there by itself.
  export CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="${CLAUDE_CODE_DISABLE_BACKGROUND_TASKS:-1}"
  # What a project starts through core/heavy.sh takes the host's lock (HOST_LOCK), when there is one.
  export AUTOLOOP_HOST_LOCK="${HOST_LOCK}" AUTOLOOP_HOST_LOCK_WAIT_S="${HOST_LOCK_WAIT_S}"
  local rc=0
  if command -v timeout >/dev/null 2>&1; then
    (cd "${REPO_ROOT}" && PATH="${run_path}" timeout "${STAGE_TIMEOUT_S}" "${cmd[@]}" > "${out_file}" 2>> "${RUN_LOG}") || rc=$?
  else
    (cd "${REPO_ROOT}" && PATH="${run_path}" "${cmd[@]}" > "${out_file}" 2>> "${RUN_LOG}") || rc=$?
  fi
  if (( rc == 124 )); then
    log "stage ${stage} hit the ${STAGE_TIMEOUT_S}s timeout"
    return 1
  fi
  # Classify from the JSON result (is_error, result text; result.py); fall back to rc.
  local verdict
  verdict="$(python3 -I "${HERE}/result.py" classify "${out_file}")"
  case "${verdict}" in
    OK) return 0 ;;
    LIMIT*) LIMIT_RESET_EPOCH="${verdict#LIMIT }"; return 75 ;;
    AUTH) log "claude is not authenticated on this machine; run 'claude' once and log in"; notify "autoloop: claude not authenticated, stopped"; exit 3 ;;
    *) log "stage ${stage} error (rc=${rc}): ${verdict}"; return 1 ;;
  esac
}

#######################################
# Sleep until the usage limit resets (or a default, doubling), notify when long.
#######################################
wait_for_limit() {
  local now sleep_s
  now="$(date -u +%s)"
  if [[ "${LIMIT_RESET_EPOCH:-0}" =~ ^[0-9]{10}$ ]] && (( LIMIT_RESET_EPOCH > now )); then
    sleep_s=$(( LIMIT_RESET_EPOCH - now + 60 ))
  else
    sleep_s="${limit_backoff_s}"
    limit_backoff_s=$(( limit_backoff_s * 2 ))
    (( limit_backoff_s > LIMIT_SLEEP_MAX_S )) && limit_backoff_s="${LIMIT_SLEEP_MAX_S}"
  fi
  log "usage limit: sleeping ${sleep_s}s"
  sprintly heartbeat --status sleeping --stage "usage limit" --detail "Usage limit reached; trying again in $(( sleep_s / 60 + 1 )) min."
  if (( sleep_s > LIMIT_NOTIFY_HOURS * 3600 )); then
    notify "autoloop: usage limit, reset in $(( sleep_s / 3600 )) h; exiting (weekly cap?). Restart kickoff.sh later."
    exit 4
  fi
  sleep "${sleep_s}"
}

#######################################
# The judge's prompt file. With ANSWER_MODE=provisional the core's prompts/judge-provisional.md (or the
# project's) is appended to it and the whole kept as log/judge.prompt.md: it tells the judge when a
# question it passes to the owner may be marked "Judge: proceed as proposed: ...".
#######################################
judge_prompt() {
  local base
  base="$(prompt_file judge)"
  if [[ "${ANSWER_MODE}" != "provisional" && "${BLOCK_SCOPE}" != "task" ]]; then
    echo "${base}"
    return
  fi
  {
    cat "${base}"
    if [[ "${ANSWER_MODE}" == "provisional" ]]; then echo; cat "$(prompt_file judge-provisional)"; fi
    # With BLOCK_SCOPE=task prompts/judge-hold.md follows: which tasks a question it passes holds.
    if [[ "${BLOCK_SCOPE}" == "task" ]]; then echo; cat "$(prompt_file judge-hold)"; fi
  } > "${LOG_DIR}/judge.prompt.md"
  echo "${LOG_DIR}/judge.prompt.md"
}

#######################################
# With BLOCK_SCOPE=task: when every open question holds named tasks only (qa.py holds) and a task or a
# verification is left that none of them holds, the loop goes on: STATUS RUNNING with a Log line, committed,
# and the questions not sent before go to the owner. The held tasks are passed over by every run until the
# answer is recorded (read from the chat before every run).
# Returns:
#   0 the loop goes on beside the open questions, 1 it waits for the owner.
#######################################
go_on_beside_questions() {
  local held open stage stamp
  [[ "${BLOCK_SCOPE}" == "task" ]] || return 1
  held="$(python3 -I "${HERE}/qa.py" holds 2>/dev/null)" || return 1
  [[ -n "${held}" ]] || return 1
  stage="$(python3 -I "${HERE}/progress.py" "${PROGRESS}" stage --assume-running --held "${held}")"
  [[ "${stage}" == "task" || "${stage}" == "verify" ]] || return 1
  open="$(python3 -I "${HERE}/qa.py" list --ids)"
  stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  sed -i.bak -e '1s/^STATUS: .*/STATUS: RUNNING/' -e "s/^UPDATED: .*/UPDATED: ${stamp}/" "${PROGRESS}" && rm -f "${PROGRESS}.bak"
  printf -- '- %s wrapper: Q%s wait(s) for the owner and hold(s) %s; the loop goes on with the other tasks and comes back to these when the answer is recorded.\n' \
    "${stamp}" "${open// /, Q}" "${held}" >> "${PROGRESS}"
  git add PROGRESS.md && git commit -q -m "autoloop: going on beside Q${open// /, Q}; ${held} held" || true
  log "Q${open// /, Q} wait(s) for the owner and hold(s) ${held}; going on with the other tasks"
  notify "autoloop: $(progress_field MILESTONE) goes on while Q${open// /, Q} wait(s) for you: only ${held} is held. The question(s) follow; reply \"Q<n> <answer>\" to each."
  python3 -I "${HERE}/qa.py" send --new || true
  return 0
}

#######################################
# Wait for the owner while every task left is held by an open question: like wait_for_answers, but one answer
# that frees a task is enough to go on.
# Returns:
#   0 a task can be worked on again, 2 Telegram not configured, 3 no answer within ANSWER_WAIT_S.
#######################################
wait_for_held() {
  local deadline left rc
  deadline=$(( $(date +%s) + ANSWER_WAIT_S ))
  while true; do
    left=$(( deadline - $(date +%s) ))
    (( left > 0 )) || left=0
    (( left < MERGE_POLL_S )) || left="${MERGE_POLL_S}"
    rc=0
    python3 -I "${HERE}/qa.py" wait --timeout "${left}" | sed '/^timeout waiting for answers$/d' || rc=$?
    [[ "$(next_stage)" == "held" ]] || return 0
    (( rc == 3 )) || return "${rc}"
    (( $(date +%s) < deadline )) || return 3
    follow_base_branch
    staging_sync now
  done
}

#######################################
# With ANSWER_MODE=provisional: go ahead on the proposal of every open question the judge marked
# "proceed as proposed" (qa.py provisional records the provisional answer, tells the owner and sets
# STATUS RUNNING when no question stays open).
# Returns:
#   0 the loop can go on (STATUS RUNNING), 1 a question still waits for the owner.
#######################################
proceed_on_proposals() {
  local taken
  [[ "${ANSWER_MODE}" == "provisional" ]] || return 1
  taken="$(python3 -I "${HERE}/qa.py" provisional | grep -E '^provisional Q' | sed 's/^provisional //' | paste -sd' ' - || true)"
  [[ -z "${taken}" ]] || log "went ahead on the proposal of ${taken}; the owner confirms or overrules"
  [[ "$(progress_field STATUS)" == "RUNNING" ]]
}

#######################################
# With ANSWER_MODE=provisional: read the chat once without waiting (qa.py poll). The owner's reply to a
# provisional answer confirms it or overrules it; an overruling adds a task and sets a done milestone
# RUNNING again. Never fails the loop.
#######################################
poll_answers() {
  local heard
  [[ "${ANSWER_MODE}" == "provisional" || "${BLOCK_SCOPE}" == "task" ]] || return 0
  heard="$(python3 -I "${HERE}/qa.py" poll 2>> "${RUN_LOG}" | paste -sd';' - || true)"
  [[ -z "${heard}" ]] || log "owner's replies: ${heard}"
}

#######################################
# The judge run: a strong model answers the open questions that the project's documents settle and
# passes the rest to the owner (a "Judge:" line under the question). Runs once per set of unjudged
# questions; the answers and the passes are appended to log/judge.log (qa.py judged), which the
# hourly status report reads.
# Returns:
#   0 every question answered (STATUS RUNNING), 1 questions remain for the owner, 2 usage limit
#   (waited; the caller loops), 3 nothing for the judge.
#######################################
judge_questions() {
  local before_open before_unjudged rc=0 summary
  before_open="$(python3 -I "${HERE}/qa.py" list --ids)"
  before_unjudged="$(python3 -I "${HERE}/qa.py" list --ids --unjudged)"
  if [[ -z "${before_unjudged}" ]]; then
    return 3
  fi
  log "judge run on Q${before_unjudged// /, Q}"
  sprintly heartbeat --status blocked --stage judge --detail "The judge run is reading the open questions."
  invoke judge "${JUDGE_MODEL}" "$(judge_prompt)" "${JUDGE_MAX_TURNS}" || rc=$?
  iteration=$(( iteration + 1 ))
  if (( rc == 75 )); then
    wait_for_limit
    return 2
  fi
  if (( dry_run )); then
    return 1
  fi
  summary="$(python3 -I "${HERE}/qa.py" judged --before-open "${before_open}" --before-unjudged "${before_unjudged}" --log "${JUDGE_LOG}")" || {
    log "judge run changed nothing; the owner is asked"
    return 1
  }
  log "judge: ${summary//$'\n'/; }"
  notify "autoloop: judge on $(progress_field MILESTONE): ${summary}"
  if [[ "$(progress_field STATUS)" == "RUNNING" ]]; then
    return 0
  fi
  return 1
}

#######################################
# Wait for the owner's answers over Telegram, up to ANSWER_WAIT_S seconds, in slices of MERGE_POLL_S:
# between two slices the base branch is merged in when it moved and the staging follows, so a loop
# that waits days for an answer still shows what landed on the base branch.
# Returns:
#   qa.py wait's: 0 every question answered, 2 Telegram not configured, 3 no answer in time or no
#   open question.
#######################################
wait_for_answers() {
  local deadline left rc
  deadline=$(( $(date +%s) + ANSWER_WAIT_S ))
  while true; do
    left=$(( deadline - $(date +%s) ))
    (( left > 0 )) || left=0
    (( left < MERGE_POLL_S )) || left="${MERGE_POLL_S}"
    rc=0
    python3 -I "${HERE}/qa.py" wait --timeout "${left}" | sed '/^timeout waiting for answers$/d' || rc=$?
    (( rc == 3 )) || return "${rc}"
    if (( $(date +%s) >= deadline )) || [[ -z "$(python3 -I "${HERE}/qa.py" list --ids)" ]]; then
      return 3
    fi
    follow_base_branch
    staging_sync now
  done
}

#######################################
# Ensure the work happens on the autoloop branch of the current milestone.
#######################################
ensure_branch() {
  local milestone branch current
  milestone="$(progress_field MILESTONE)"
  branch="${AUTOLOOP_BRANCH:-autoloop/${milestone}}"
  current="$(git -C "${REPO_ROOT}" rev-parse --abbrev-ref HEAD)"
  if [[ "${current}" != "${branch}" ]]; then
    if (( dry_run )); then
      log "dry-run: would switch to branch ${branch} (now ${current})"
      return
    fi
    if git -C "${REPO_ROOT}" show-ref --verify --quiet "refs/heads/${branch}"; then
      git -C "${REPO_ROOT}" checkout -q "${branch}"
    else
      git -C "${REPO_ROOT}" checkout -q -b "${branch}"
    fi
    log "on branch ${branch}"
  fi
}

#######################################
# The runs that judge (plan, verify, judge) need the strong model: a cheaper alias here is a setup
# error, as is a DEPENDABOT_MERGE or a DEPENDABOT_TRIAGE the loop does not know, or a staging
# setting that cannot work.
#######################################
check_settings() {
  local m
  for m in "${PLAN_MODEL}" "${VERIFY_MODEL}" "${JUDGE_MODEL}"; do
    if [[ ! "${m,,}" =~ (opus|fable) ]]; then
      echo "PLAN_MODEL, VERIFY_MODEL and JUDGE_MODEL must be a Fable or Opus model, got '${m}'" >&2
      exit 3
    fi
  done
  case "${DEPENDABOT_MERGE}" in
    squash|merge|rebase|report|ignore) ;;
    *) echo "DEPENDABOT_MERGE must be squash, merge, rebase, report or ignore, got '${DEPENDABOT_MERGE}'" >&2; exit 3 ;;
  esac
  case "${DEPENDABOT_TRIAGE}" in
    judge|off) ;;
    *) echo "DEPENDABOT_TRIAGE must be judge or off, got '${DEPENDABOT_TRIAGE}'" >&2; exit 3 ;;
  esac
  case "${DEPENDABOT_RED}" in
    report|task) ;;
    *) echo "DEPENDABOT_RED must be report or task, got '${DEPENDABOT_RED}'" >&2; exit 3 ;;
  esac
  case "${ANSWER_MODE}" in
    wait|provisional) ;;
    *) echo "ANSWER_MODE must be wait or provisional, got '${ANSWER_MODE}'" >&2; exit 3 ;;
  esac
  case "${MILESTONE_MERGE}" in
    wait|squash|merge|rebase) ;;
    *) echo "MILESTONE_MERGE must be wait, squash, merge or rebase, got '${MILESTONE_MERGE}'" >&2; exit 3 ;;
  esac
  case "${BLOCK_SCOPE}" in
    loop|task) ;;
    *) echo "BLOCK_SCOPE must be loop or task, got '${BLOCK_SCOPE}'" >&2; exit 3 ;;
  esac
  local number
  for number in PRE_VERIFY_TIMEOUT_S PRE_VERIFY_LIMIT REOPEN_ESCALATE_AFTER GATE_EVERY HOST_LOCK_WAIT_S STAGING_MIN_INTERVAL_S; do
    if [[ ! "${!number}" =~ ^[0-9]+$ ]]; then
      echo "${number} must be a number, got '${!number}'" >&2
      exit 3
    fi
  done
  if (( REOPEN_ESCALATE_AFTER > 0 )) && [[ ! "${ESCALATE_MODEL,,}" =~ (opus|fable) ]]; then
    echo "ESCALATE_MODEL must be a Fable or Opus model, got '${ESCALATE_MODEL}'" >&2
    exit 3
  fi
  if [[ "${LOCAL_GATE_BEFORE_PR}" != "0" && "${LOCAL_GATE_BEFORE_PR}" != "1" ]]; then
    echo "LOCAL_GATE_BEFORE_PR must be 0 or 1, got '${LOCAL_GATE_BEFORE_PR}'" >&2
    exit 3
  fi
  local name
  # shellcheck disable=SC2086
  for name in ${STAGING_SERVICES}; do
    [[ "${name}" =~ ^[A-Za-z][A-Za-z0-9_-]*$ ]] \
      || { echo "a name in STAGING_SERVICES is letters, digits, _ and -, starting with a letter, got '${name}'" >&2; exit 3; }
  done
  if [[ -n "${BOARD_BRANCH}" ]]; then
    if [[ "${BOARD_BRANCH}" == "${BASE_BRANCH}" || "${BOARD_BRANCH}" == autoloop/* ]] \
      || ! git check-ref-format "refs/heads/${BOARD_BRANCH}"; then
      echo "BOARD_BRANCH must be a branch of its own, neither ${BASE_BRANCH} nor autoloop/..., got '${BOARD_BRANCH}'" >&2
      exit 3
    fi
    if [[ -n "${AUTOLOOP_BRANCH:-}" ]]; then
      echo "AUTOLOOP_BRANCH cannot be set with BOARD_BRANCH: each claimed milestone has its own branch" >&2
      exit 3
    fi
    for number in BOARD_STALE_H BOARD_BEAT_S; do
      if [[ ! "${!number}" =~ ^[1-9][0-9]*$ ]]; then
        echo "${number} must be a number above 0, got '${!number}'" >&2
        exit 3
      fi
    done
  fi
  if [[ -n "${STAGING_SERVICES}" && -z "${STAGING_UP}" ]]; then
    echo "STAGING_SERVICES names ${STAGING_SERVICES} but STAGING_UP is empty: set the command that starts them, or empty STAGING_SERVICES" >&2
    exit 3
  fi
  if [[ ! "${STAGING_PORT_BASE}" =~ ^[0-9]+$ ]] || (( STAGING_PORT_BASE < 1 || STAGING_PORT_BASE > 65535 )); then
    echo "STAGING_PORT_BASE must be a port number, got '${STAGING_PORT_BASE}'" >&2
    exit 3
  fi
  if [[ "${STAGING_KEEP}" != "0" && "${STAGING_KEEP}" != "1" ]]; then
    echo "STAGING_KEEP must be 0 or 1, got '${STAGING_KEEP}'" >&2
    exit 3
  fi
  if [[ ! "${STAGING_READY_S}" =~ ^[0-9]+$ ]]; then
    echo "STAGING_READY_S must be a number of seconds, got '${STAGING_READY_S}'" >&2
    exit 3
  fi
  if [[ -n "${STAGING_CHECK}" && -z "${STAGING_UP}" ]]; then
    echo "STAGING_CHECK is set but STAGING_UP is empty: a check needs the staging it runs against" >&2
    exit 3
  fi
  if [[ ! "${STAGING_CHECK_S}" =~ ^[0-9]+$ ]]; then
    echo "STAGING_CHECK_S must be a number of seconds, got '${STAGING_CHECK_S}'" >&2
    exit 3
  fi
  local tool
  for tool in ${AGENT_TOOLS}; do
    case "${tool}" in
      web-guidance|graphify) ;;
      *) echo "AGENT_TOOLS knows web-guidance and graphify, got '${tool}'" >&2; exit 3 ;;
    esac
  done
  if [[ ! "${AGENT_GRAPH_TIMEOUT_S}" =~ ^[0-9]+$ ]]; then
    echo "AGENT_GRAPH_TIMEOUT_S must be a number of seconds, got '${AGENT_GRAPH_TIMEOUT_S}'" >&2
    exit 3
  fi
}

#######################################
# The cap ends the wrapper with work left, so PROGRESS.md says it: STATUS RUNNING becomes STOPPED with a Log
# line, committed, and the hourly status report shows that the loop is down. BLOCKED and MILESTONE_DONE stay
# as they are: they already say what the loop waits for, and the next start needs them.
#######################################
mark_stopped() {
  local stamp
  [[ "$(progress_field STATUS)" == "RUNNING" ]] || return 0
  stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  sed -i.bak -e '1s/^STATUS: .*/STATUS: STOPPED/' -e "s/^UPDATED: .*/UPDATED: ${stamp}/" "${PROGRESS}" && rm -f "${PROGRESS}.bak"
  printf -- '- %s wrapper: stopped at the iteration cap %s with work left (stages in a row without a task verified); starting the loop again continues.\n' \
    "${stamp}" "${MAX_ITERATIONS}" >> "${PROGRESS}"
  git add PROGRESS.md && git commit -q -m "autoloop: stopped at the iteration cap ${MAX_ITERATIONS}" || true
}

#######################################
# A start after the cap: STATUS STOPPED goes back to RUNNING, committed. A dry run changes nothing.
#######################################
resume_stopped() {
  [[ "$(progress_field STATUS)" == "STOPPED" ]] || return 0
  if (( dry_run )); then
    log "dry-run: would set STATUS RUNNING (STOPPED at the iteration cap)"
    return 0
  fi
  sed -i.bak -e '1s/^STATUS: .*/STATUS: RUNNING/' -e "s/^UPDATED: .*/UPDATED: $(date -u +%Y-%m-%dT%H:%M:%SZ)/" "${PROGRESS}" && rm -f "${PROGRESS}.bak"
  git add PROGRESS.md && git commit -q -m "autoloop: started again after the iteration cap" || true
  log "STATUS STOPPED (the iteration cap): set RUNNING, continuing"
}

main() {
  cd "${REPO_ROOT}"
  [[ -f "${PROGRESS}" ]] || { echo "missing ${PROGRESS}" >&2; exit 3; }
  check_settings
  if (( print_stage )); then
    next_stage
    exit 0
  fi
  if ! (( dry_run )) && ! command -v "${CLAUDE_BIN}" >/dev/null 2>&1; then
    echo "claude CLI not found (CLAUDE_BIN=${CLAUDE_BIN})" >&2
    exit 3
  fi
  board_start
  ensure_branch
  resume_stopped
  (( dry_run )) || agent_tools_setup
  staging_start
  # staging_start set its own EXIT trap; this one replaces it and stops the staging as well.
  sprintly_start
  trap loop_exit EXIT

  local iteration=0 no_progress=0 no_commit=0 no_progress_blocks=0 judge_allowed=1 progress_repairs=0 limit_backoff_s="${LIMIT_SLEEP_DEFAULT_S}"
  local stage head_before progress_before rc=0 verified_before unblocked=0
  verified_before="$(python3 -I "${HERE}/progress.py" "${PROGRESS}" verified-count)"
  while (( iteration < MAX_ITERATIONS )); do
    (( dry_run )) || board_watch "$(progress_field MILESTONE)"
    (( dry_run )) || check_dependabot_prs
    (( dry_run )) || follow_base_branch
    (( dry_run )) || poll_answers
    stage="$(next_stage)"
    # A loop that is about to wait shows its head at once; between two runs STAGING_MIN_INTERVAL_S may hold it back.
    case "${stage}" in
      plan|task|verify) staging_sync ;;
      *) staging_sync now ;;
    esac
    if [[ "${stage}" == "task" || "${stage}" == "verify" || "${stage}" == "plan" ]] && ! (( dry_run || once )) && ! gate_every; then
      continue   # the gate was red: its fix task is the next task
    fi
    if [[ "${stage}" == "verify" ]] && ! (( dry_run )) && ! pre_verify; then
      (( once )) && exit 0
      continue   # reopened by the wrapper's own check: the implementer runs next
    fi
    # Sprintly sees the files as the last run left them, and what happens next.
    case "${stage}" in
      held) sprintly sync --status blocked --stage questions ;;
      blocked) sprintly sync --status blocked --stage questions ;;
      milestone_done) sprintly sync --status waiting_merge --stage "pull request" ;;
      plan|task|verify) sprintly sync --status running --stage "${stage}" ;;
    esac
    case "${stage}" in
      blocked)
        log "STATUS BLOCKED: see QUESTIONS.md"
        rc=3
        if (( judge_allowed )); then
          rc=0
          judge_questions || rc=$?
        fi
        if (( rc == 2 )); then
          continue   # usage limit: the judge runs again
        fi
        if (( dry_run || once )); then
          log "stopping after one stage (--once/--dry-run)"
          exit 0
        fi
        if (( rc == 0 )); then
          log "every question answered by the judge; resuming"
          continue
        fi
        if proceed_on_proposals; then
          log "no question waits for the owner; resuming on the provisional answers"
          continue
        fi
        if go_on_beside_questions; then
          continue
        fi
        if [[ -z "$(python3 -I "${HERE}/qa.py" list --ids)" ]] && (( unblocked < 2 )); then
          # BLOCKED with every question answered (a run answered one and left the status): nothing to wait for.
          unblocked=$(( unblocked + 1 ))
          sed -i.bak '1s/^STATUS: .*/STATUS: RUNNING/' "${PROGRESS}" && rm -f "${PROGRESS}.bak"
          git add PROGRESS.md && git commit -q -m "autoloop: no question is open, STATUS RUNNING again" || true
          log "STATUS BLOCKED but no question is open; set RUNNING, resuming"
          continue
        fi
        log "waiting for the owner's answers"
        notify "autoloop: BLOCKED on $(progress_field MILESTONE). $(python3 -I "${HERE}/qa.py" list --ids | wc -w) question(s) for you in QUESTIONS.md; they follow. Reply \"Q<n> <answer>\" to each."
        python3 -I "${HERE}/qa.py" send || true
        sprintly heartbeat --status blocked --stage "owner" --detail "Waiting for the owner's answers."
        if wait_for_answers && [[ "$(progress_field STATUS)" == "RUNNING" ]]; then
          unblocked=0
          log "questions answered over Telegram; resuming"
          notify "autoloop: answers recorded in DECISIONS.md, resuming $(progress_field MILESTONE)"
          continue
        fi
        log "blocked with no answer path (Telegram not configured, no open question, or timeout): fix the files and restart"
        notify "autoloop: still BLOCKED and cannot wait for an answer; see QUESTIONS.md and kickoff.log"
        exit 2 ;;
      held)
        # Every task left is held by a question the owner has not answered (BLOCK_SCOPE=task).
        log "every task left is held by an open question ($(held_tasks)); waiting for the owner's answers"
        if (( dry_run || once )); then
          log "stopping after one stage (--once/--dry-run)"
          exit 0
        fi
        notify "autoloop: $(progress_field MILESTONE) now waits for you: every task left ($(held_tasks)) is held by Q$(python3 -I "${HERE}/qa.py" list --ids | sed 's/ /, Q/g'). Reply \"Q<n> <answer>\"."
        python3 -I "${HERE}/qa.py" send --new || true
        sprintly heartbeat --status blocked --stage "owner" --detail "Every task left is held by an open question; waiting for the owner's answers."
        if wait_for_held; then
          log "questions answered over Telegram; resuming"
          continue
        fi
        log "held with no answer path (Telegram not configured, or no answer in time): answer in QUESTIONS.md and restart"
        notify "autoloop: every task left is held and the loop cannot wait for an answer; see QUESTIONS.md and kickoff.log"
        exit 2 ;;
      milestone_done)
        local done_ms next_ms pr_url
        done_ms="$(progress_field MILESTONE)"
        log "milestone ${done_ms} done"
        if ! command -v gh >/dev/null 2>&1; then
          notify "autoloop: milestone ${done_ms} DONE on branch $(git rev-parse --abbrev-ref HEAD); gh is not installed, so open the pull request, merge it, set the next MILESTONE and STATUS: RUNNING by hand."
          exit 0
        fi
        if [[ "${LOCAL_GATE_BEFORE_PR}" == "1" ]] && ! gate_before_pr; then
          log "local gate red on ${done_ms} before its pull request: ${pr_failing}"
          reopen_for_ci "${pr_failing}"
          continue
        fi
        archive_milestone
        pr_url="$(open_pr)" || { notify "autoloop: milestone ${done_ms} DONE but the push or pull request failed; see kickoff.log"; exit 3; }
        if [[ "${MILESTONE_MERGE}" == "wait" ]]; then
          notify "autoloop: milestone ${done_ms} DONE. Pull request: ${pr_url}. The loop watches its checks and waits for the merge, then starts the next milestone."
          sprintly sync --status waiting_merge --stage "merge" --detail "Pull request open; waiting for its checks and the merge." --pr-url "${pr_url}"
        else
          notify "autoloop: milestone ${done_ms} DONE. Pull request: ${pr_url}. The loop watches its checks, merges it when they are green (${MILESTONE_MERGE}) and starts the next milestone."
          sprintly sync --status waiting_merge --stage "merge" --detail "Pull request open; the loop merges it when its checks are green." --pr-url "${pr_url}"
        fi
        rc=0
        wait_for_pr || rc=$?
        case "${rc}" in
          1)
            notify "autoloop: the pull request for ${done_ms} was closed without merging; stopped. Reopen or merge it and restart."
            exit 2 ;;
          2)
            log "check failed on the ${done_ms} pull request: ${pr_failing}"
            reopen_for_ci "${pr_failing}"
            continue ;;
          3)
            notify "autoloop: CI is green on the pull request for ${done_ms} but carries warning annotations; the milestone is reopened so the planning run considers them. $(tail -1 "${PROGRESS}" | cut -c1-300)"
            continue ;;
          4)
            notify "autoloop: ${done_ms} is reopened while its pull request waited: you overruled a provisional answer. $(tail -1 "${PROGRESS}" | cut -c1-300)"
            continue ;;
        esac
        if [[ -n "${BOARD_BRANCH}" ]]; then
          next_ms=""
          # Tagged here and not with the next milestone: this loop may find none left, or wait long for one.
          if git fetch -q "${GIT_REMOTE}" "${BASE_BRANCH}" 2>> "${RUN_LOG}"; then tag_milestone "${done_ms}" FETCH_HEAD; fi
          if board_take ""; then next_ms="${BOARD_MILESTONE}"; fi
        else
          next_ms="$(next_milestone "${done_ms}")"
        fi
        if [[ -z "${next_ms}" ]]; then
          notify "autoloop: ${done_ms} merged and it was the last milestone in MILESTONES.md${BOARD_BRANCH:+ that no other loop has claimed}. Done."
          sprintly sync --status finished --stage "" --detail "${done_ms} merged; it was the last milestone."
          exit 0
        fi
        start_next_milestone "${next_ms}" || exit 3
        iteration=0   # the cap bounds one milestone's stages, not the wrapper's lifetime
        notify "autoloop: ${done_ms} merged; starting ${next_ms} ($(milestone_title "${next_ms}"))."
        continue ;;
      stopped)
        log "STATUS STOPPED: the iteration cap ended the last run; a start sets it RUNNING"
        exit 0 ;;
      bad_status)
        log "PROGRESS.md STATUS line is not RUNNING/BLOCKED/MILESTONE_DONE/STOPPED"
        exit 3 ;;
      bad_progress)
        log "PROGRESS.md has a task field outside a task: $(orphan_field)"
        notify "autoloop: PROGRESS.md has a task field outside a task (line $(orphan_field)); fix it and restart."
        exit 3 ;;
    esac

    head_before="$(git rev-parse HEAD)"
    progress_before="$(md5sum "${PROGRESS}" 2>/dev/null || md5 -q "${PROGRESS}")"
    rc=0
    case "${stage}" in
      plan)   invoke plan   "${PLAN_MODEL}"   "$(prompt_file plan)"   "${PLAN_MAX_TURNS}"   || rc=$? ;;
      task)   invoke task   "$(task_model)"   "$(prompt_file task)"   "${TASK_MAX_TURNS}"   || rc=$? ;;
      verify) invoke verify "${VERIFY_MODEL}" "$(prompt_file verify)" "${VERIFY_MAX_TURNS}" || rc=$? ;;
    esac
    iteration=$(( iteration + 1 ))
    # The cap bounds the stages in a row that verified no task: a loop that gets its tasks verified goes on.
    if [[ "$(python3 -I "${HERE}/progress.py" "${PROGRESS}" verified-count)" != "${verified_before}" ]]; then
      verified_before="$(python3 -I "${HERE}/progress.py" "${PROGRESS}" verified-count)"
      iteration=0
    fi

    if (( rc == 75 )); then
      wait_for_limit
      continue   # same stage again
    fi
    limit_backoff_s="${LIMIT_SLEEP_DEFAULT_S}"

    # A run that left a task field outside a task (it overwrote a task heading) is undone and retried;
    # after PROGRESS_REPAIR_LIMIT such runs in a row the damage stays and the next pass stops (bad_progress).
    if [[ -n "$(orphan_field)" ]]; then
      if (( progress_repairs < PROGRESS_REPAIR_LIMIT )) && repair_progress "${stage}" "${head_before}"; then
        progress_repairs=$(( progress_repairs + 1 ))
        (( dry_run || once )) && exit 0
        continue
      fi
    else
      progress_repairs=0
    fi

    if (( dry_run || once )); then
      log "stopping after one stage (--once/--dry-run)"
      exit 0
    fi

    local progress_after blocked_after=0 detail=""
    progress_after="$(md5sum "${PROGRESS}" 2>/dev/null || md5 -q "${PROGRESS}")"
    if [[ "$(git rev-parse HEAD)" != "${head_before}" ]]; then
      no_progress=0
      no_commit=0
    else
      no_commit=$(( no_commit + 1 ))
      if [[ "${progress_after}" == "${progress_before}" ]]; then
        no_progress=$(( no_progress + 1 ))
        log "no commit and no PROGRESS.md change after ${stage} (${no_progress}/${NO_PROGRESS_LIMIT})"
      else
        log "no commit after ${stage}, PROGRESS.md changed but not committed (${no_commit}/${NO_COMMIT_LIMIT})"
        detail=" (PROGRESS.md was changed but never committed)"
      fi
      if (( no_progress >= NO_PROGRESS_LIMIT )); then
        blocked_after="${no_progress}"
      elif (( no_commit >= NO_COMMIT_LIMIT )); then
        blocked_after="${no_commit}"
      fi
      if (( blocked_after )); then
        sed -i.bak '1s/^STATUS: .*/STATUS: BLOCKED/' "${PROGRESS}" && rm -f "${PROGRESS}.bak"
        local next_q last_result reason
        next_q="$(next_question_id)"
        last_result="$(ls -t "${LOG_DIR}"/*-"${stage}".json 2>/dev/null | sed -n 1p || true)"
        reason="$(run_reason "${last_result}")"
        printf '\n## Q%s (%s): no progress after %d %s runs; what should the loop do?\nContext: %d %s runs ended with no commit%s. Last result: %s\nThe last run said: %s\nProposed: read that file, fix the cause (a refused command, too few turns, a failing acceptance), answer with the instruction for the next run.\nAnswer:\n' \
          "${next_q}" "$(date -u +%F)" "${blocked_after}" "${stage}" "${blocked_after}" "${stage}" "${detail}" "${last_result:-none}" "${reason}" >> "${QUESTIONS}"
        git add PROGRESS.md QUESTIONS.md && git commit -q -m "autoloop: blocked after ${blocked_after} runs without progress" || true
        no_progress_blocks=$(( no_progress_blocks + 1 ))
        if (( no_progress_blocks >= 2 )); then
          # The judge already answered one such block in this run and the runs still make no progress:
          # the owner is asked directly.
          judge_allowed=0
        fi
        no_progress=0
        no_commit=0
        notify "autoloop: BLOCKED, no progress after ${blocked_after} ${stage} runs on $(progress_field MILESTONE). The last run said: ${reason} The judge reads it next."
        continue   # the blocked branch: the judge, then the owner
      fi
    fi
    if ! git diff --quiet || ! git diff --cached --quiet; then
      log "warning: uncommitted changes left after ${stage}; the next run must commit or revert them"
    fi
  done
  log "iteration cap ${MAX_ITERATIONS} reached"
  mark_stopped
  notify "autoloop: iteration cap reached on $(progress_field MILESTONE): ${MAX_ITERATIONS} stages in a row verified no task. STATUS $(progress_field STATUS): the loop is down; look at the last tasks in PROGRESS.md, then start it again to continue"
}

main "$@"

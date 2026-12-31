#!/usr/bin/env bash
#
# The checks of the milestone's pull request: waiting for the merge, judging the checks on the
# pull request's head, the local gate when GitHub refuses the jobs for billing, the warning
# annotations of a green run, merging the base branch in, and reopening the milestone with a task
# that makes CI green.
#
# Part of the autoloop core: kickoff.sh sources this file from its own checkout (lib/pr.sh) after
# the settings; log, notify, progress_field, prompt_file and invoke are kickoff.sh's. Not a program
# of its own.

#######################################
# The warning and failure annotations of a workflow run's jobs, one per line; notices are left out.
# Arguments:
#   The run id.
#######################################
run_annotations() {
  local job
  for job in $(gh api "repos/{owner}/{repo}/actions/runs/$1/jobs" --jq '.jobs[].id' 2>/dev/null); do
    gh api --paginate "repos/{owner}/{repo}/check-runs/${job}/annotations" \
      --jq '.[] | select(.annotation_level != "notice") | "\(.annotation_level): \(.path):\(.start_line) \(.message)"' \
      2>/dev/null || true
  done
}

#######################################
# A green run with warning annotations is considered, not waved through. The first time a set of
# annotations is seen in a milestone it is saved under log/ci-annotations-<sha>.txt, STATUS goes
# back to RUNNING with a Log line naming the file, and PROGRESS.md is committed: the planning run
# reads the file and writes a task for each warning it can resolve within the documents, a question
# in QUESTIONS.md for one it cannot, and a Log line for one that needs nothing. The same set seen
# again in the milestone passes.
# Arguments:
#   Where the run was seen ("the branch" or "the pull request"), then the run ids.
# Returns:
#   0 nothing new, 1 MILESTONE_DONE withdrawn.
#######################################
consider_annotations() {
  local where="$1" sha milestone lines digest seen file stamp count id
  shift
  sha="$(git rev-parse HEAD)"
  milestone="$(progress_field MILESTONE)"
  lines="$(for id in "$@"; do run_annotations "${id}"; done | sort -u)"
  if [[ -z "${lines}" ]]; then
    return 0
  fi
  digest="$(printf '%s\n' "${lines}" | sha256sum | cut -c1-16)"
  seen="${LOG_DIR}/ci-annotations-seen"
  if [[ -f "${seen}" ]] && grep -qx "${milestone} ${digest}" "${seen}"; then
    log "CI annotations on ${sha:0:7} were already considered in ${milestone} (${digest})"
    return 0
  fi
  file="${LOG_DIR}/ci-annotations-${sha:0:7}.txt"
  printf '%s\n' "${lines}" > "${file}"
  echo "${milestone} ${digest}" >> "${seen}"
  count="$(wc -l < "${file}")"
  stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  sed -i.bak -e '1s/^STATUS: .*/STATUS: RUNNING/' -e "s/^UPDATED: .*/UPDATED: ${stamp}/" "${PROGRESS}" && rm -f "${PROGRESS}.bak"
  printf -- '- %s wrapper: CI green on %s (%s, runs %s) with %s warning annotation(s), listed in %s/log/ci-annotations-%s.txt; MILESTONE_DONE withdrawn so the planning run considers them: a task for each it can resolve within the documents, a question in QUESTIONS.md for one it cannot, a Log line for one that needs nothing. First: %s\n' \
    "${stamp}" "${where}" "${sha:0:7}" "$*" "${count}" "${AUTOLOOP_REL}" "${sha:0:7}" "$(head -1 "${file}" | cut -c1-200)" >> "${PROGRESS}"
  git add PROGRESS.md
  git commit -q -m "Reopen ${milestone}: ${count} CI annotation(s) on ${sha:0:7} to consider"
  log "CI green on ${where} at ${sha:0:7} with ${count} annotation(s); ${milestone} reopened to consider them (${file})"
  return 1
}

#######################################
# True when every failing check is a job GitHub refused to start for billing (a failed payment or
# the spending limit): no step ran, so the check says nothing about the code.
# Arguments:
#   The failing check lines from gh, "<bucket> <name> <link>".
#######################################
billing_refused() {
  local ids id
  ids="$(grep -oE 'runs/[0-9]+' <<< "$1" | cut -d/ -f2 | sort -u)"
  [[ -n "${ids}" ]] || return 1
  for id in ${ids}; do
    run_annotations "${id}" | grep -qiE 'account payments have failed|spending limit' || return 1
  done
}

#######################################
# With a board (BOARD_BRANCH) the base branch carries what other loops finished, so both sides changed the
# files every milestone writes. In a merge that is not committed yet: PROGRESS.md and QUESTIONS.md stay this
# milestone's own (the other's are in its archive), and DECISIONS.md and HISTORY.md keep the lines both sides
# added (merge_added.py).
# Returns:
#   0 no conflict is left, 1 the owner has to merge.
#######################################
settle_shared_files() {
  local file stages rc=0
  if [[ "$(git show "MERGE_HEAD:PROGRESS.md" 2>/dev/null | sed -n 's/^MILESTONE: *//p' | head -1)" != "$(progress_own_milestone)" ]]; then
    git checkout -q HEAD -- PROGRESS.md QUESTIONS.md || return 1
  fi
  stages="$(mktemp -d)"
  for file in DECISIONS.md HISTORY.md; do
    [[ -n "$(git ls-files -u -- "${file}")" ]] || continue
    if git show ":1:${file}" > "${stages}/base" && git show ":2:${file}" > "${stages}/ours" \
      && git show ":3:${file}" > "${stages}/theirs" \
      && python3 -I "${HERE}/merge_added.py" "${stages}/ours" "${stages}/base" "${stages}/theirs" > "${stages}/merged"; then
      cat "${stages}/merged" > "${file}"
      git add "${file}"
    else
      rc=1
    fi
  done 2>> "${RUN_LOG}"
  rm -rf "${stages}"
  (( rc == 0 )) && [[ -z "$(git ls-files -u)" ]]
}

#######################################
# The milestone of the branch's committed PROGRESS.md (the working copy may hold a conflict).
#######################################
progress_own_milestone() {
  git show HEAD:PROGRESS.md | sed -n 's/^MILESTONE: *//p' | head -1
}

#######################################
# Merge the base branch into the current (milestone) branch after something landed on it, so the
# runs build against it and the milestone's pull request stays mergeable. The caller pushes when
# the branch has a pull request. A conflict is the owner's: the merge is aborted and told.
# Arguments:
#   What landed on the base branch, for the merge commit's message.
# Returns:
#   0 merged or nothing to merge, 1 the fetch or the merge failed.
#######################################
merge_base_branch() {
  local branch
  branch="$(git rev-parse --abbrev-ref HEAD)"
  git fetch -q "${GIT_REMOTE}" "${BASE_BRANCH}" >> "${RUN_LOG}" 2>&1 || { log "fetch of ${BASE_BRANCH} failed"; return 1; }
  if git merge-base --is-ancestor "${GIT_REMOTE}/${BASE_BRANCH}" HEAD; then
    return 0
  fi
  if [[ -n "${BOARD_BRANCH:-}" ]]; then
    git merge -q --no-commit --no-ff "${GIT_REMOTE}/${BASE_BRANCH}" >> "${RUN_LOG}" 2>&1 || true
    if git rev-parse -q --verify MERGE_HEAD >/dev/null && settle_shared_files \
      && git commit -q -m "Merge ${BASE_BRANCH} into ${branch}: $1" >> "${RUN_LOG}" 2>&1; then
      log "merged ${BASE_BRANCH} into ${branch} ($1)"
      return 0
    fi
  elif git merge -q --no-edit -m "Merge ${BASE_BRANCH} into ${branch}: $1" "${GIT_REMOTE}/${BASE_BRANCH}" >> "${RUN_LOG}" 2>&1; then
    log "merged ${BASE_BRANCH} into ${branch} ($1)"
    return 0
  fi
  git merge --abort >> "${RUN_LOG}" 2>&1 || true
  log "merge of ${BASE_BRANCH} into ${branch} failed after $1; left for the owner"
  notify "autoloop: ${BASE_BRANCH} does not merge cleanly into ${branch} after $1; merge it by hand before the milestone's pull request."
  return 1
}

#######################################
# The checks of a commit without the cancelled ones of a run another run replaced: a workflow with
# one concurrency group per branch cancels the push run when the pull request's run of the same
# commit starts, and those cancelled checks say nothing about the code. A cancelled check is left
# out when a check of another run (the run id in its link) passed, failed or is pending; the jobs
# of the replacing run that wait for an earlier job are not listed yet, so names are not compared.
# Cancelled checks with no other run stay: somebody stopped the run, and it is told.
# Arguments:
#   The check lines from gh, "<bucket> <name> <link>".
#######################################
live_checks() {
  awk '
    { run = ""; if (match($NF, /runs\/[0-9]+/)) run = substr($NF, RSTART, RLENGTH)
      line[NR] = $0; bucket[NR] = $1; runs[NR] = run
      if ($1 == "pass" || $1 == "fail" || $1 == "pending") live[run] = 1 }
    END {
      for (i = 1; i <= NR; i++) {
        other = 0
        for (r in live) if (r != runs[i]) other = 1
        if (!(bucket[i] == "cancel" && other)) print line[i]
      }
    }
  ' <<< "$1"
}

#######################################
# Keep the milestone branch on top of the base branch: when the base branch moved by something the
# loop did not merge itself (a push, a pull request merged by hand) it is merged in, so the runs,
# the staging and the milestone's pull request always carry everything on it. Called between runs,
# on every poll of a waiting pull request and while the loop waits for an answer. Uncommitted work
# of a run postpones the merge to the next clean pass; a base branch that conflicts is told once
# per commit of it and left to the owner. Without the remote there is nothing to follow.
# Globals:
#   base_left: the base branch commit that did not merge. base_waits: the one postponed.
#######################################
follow_base_branch() {
  local base what
  git remote get-url "${GIT_REMOTE}" >/dev/null 2>&1 || return 0
  git fetch -q "${GIT_REMOTE}" "${BASE_BRANCH}" >> "${RUN_LOG}" 2>&1 || return 0
  base="$(git rev-parse -q --verify "${GIT_REMOTE}/${BASE_BRANCH}^{commit}" 2>/dev/null)" || return 0
  if git merge-base --is-ancestor "${base}" HEAD || [[ "${base}" == "${base_left:-}" ]]; then
    return 0
  fi
  if ! git diff --quiet || ! git diff --cached --quiet; then
    if [[ "${base}" != "${base_waits:-}" ]]; then
      base_waits="${base}"
      log "${BASE_BRANCH} moved to ${base:0:7}; merged in once the uncommitted changes are committed or reverted"
    fi
    return 0
  fi
  what="$(git log -1 --format=%s "${base}" | cut -c1-80)"
  merge_base_branch "${what} (${base:0:7})" || base_left="${base}"
}

#######################################
# The local stand-in for CI: runs LOCAL_GATE from the repository root, its output saved under log/.
# Outputs:
#   The log file.
# Returns:
#   The gate's exit status.
#######################################
run_local_gate() {
  local file rc=0
  file="${LOG_DIR}/local-gate-$(git rev-parse --short HEAD).log"
  # Under the host's lock when there is one (HOST_LOCK; core/heavy.sh), so that two loops do not gate at once.
  { echo "# local gate: ${LOCAL_GATE}"
    AUTOLOOP_HOST_LOCK="${HOST_LOCK:-}" AUTOLOOP_HOST_LOCK_WAIT_S="${HOST_LOCK_WAIT_S:-1800}" \
      timeout "${LOCAL_GATE_TIMEOUT_S:-7200}" "${HERE}/heavy.sh" bash -c "${LOCAL_GATE}"; } > "${file}" 2>&1 || rc=$?
  echo "${file}"
  return "${rc}"
}

#######################################
# The gate during the milestone (GATE_EVERY=<n>): LOCAL_GATE runs after every n verified tasks, between two
# runs, on a clean working tree, so that what the tasks broke together shows while its cause is a few tasks
# old and not when the milestone is called done. Green is kept like the gate's before the pull request
# (log/local-gate-green), so an unchanged head is not gated again there. Red adds a task that makes the gate
# green, placed before the first open task (ci_task.py), committed and told.
# Returns:
#   0 no gate was due or it was green, 1 red: a fix task was added.
#######################################
gate_every() {
  local state="${LOG_DIR}/gate-every" milestone verified last_ms="" last_count=0 head gate_log task_id
  (( ${GATE_EVERY:-0} > 0 )) || return 0
  milestone="$(progress_field MILESTONE)"
  verified="$(python3 -I "${HERE}/progress.py" "${PROGRESS}" verified-count)"
  if [[ -f "${state}" ]]; then read -r last_ms last_count < "${state}" || true; fi
  [[ "${last_ms}" == "${milestone}" && "${last_count}" =~ ^[0-9]+$ ]] || last_count=0
  (( verified - last_count >= GATE_EVERY )) || return 0
  git diff --quiet && git diff --cached --quiet || return 0
  echo "${milestone} ${verified}" > "${state}"
  head="$(git rev-parse HEAD)"
  log "running the local gate on ${head:0:7} after ${verified} verified tasks of ${milestone}: ${LOCAL_GATE}"
  if gate_log="$(run_local_gate)"; then
    echo "${head}" > "${LOG_DIR}/local-gate-green"
    log "local gate green on ${head:0:7} (${gate_log})"
    return 0
  fi
  task_id="$(python3 -I "${HERE}/ci_task.py" "${PROGRESS}" "${milestone}" "${head:0:7}" local-gate "" "${gate_log}" "${CI_FIX_ACCEPTANCE}" "${verified}")" || {
    log "local gate red on ${head:0:7} after ${verified} verified tasks, but its fix task could not be written (${gate_log})"
    notify "autoloop: the gate is RED on ${milestone} after ${verified} verified tasks and the fix task could not be written; see ${gate_log}"
    return 0
  }
  git add PROGRESS.md && git commit -q -m "Add ${task_id}: the gate is red after ${verified} verified tasks of ${milestone}" || true
  log "local gate red on ${head:0:7} after ${verified} verified tasks; ${task_id} makes it green, log ${gate_log}"
  notify "autoloop: the gate is RED on ${milestone} after ${verified} verified tasks (commit ${head:0:7}); ${task_id} makes it green before the next task."
  return 1
}

#######################################
# Merge the milestone's green pull request with the MILESTONE_MERGE method, only while its head is the
# commit whose checks were read. A merge GitHub refuses is told and left to the owner.
# Arguments:
#   The branch, the head commit that is green.
# Returns:
#   0 merged, 1 not merged (MILESTONE_MERGE=wait, or the merge failed).
#######################################
merge_milestone_pr() {
  local branch="$1" head="$2" milestone waiting=""
  [[ "${MILESTONE_MERGE:-wait}" != "wait" ]] || return 1
  milestone="$(progress_field MILESTONE)"
  if declare -F poll_answers >/dev/null; then
    waiting="$(python3 -I "${HERE}/qa.py" list --ids --provisional 2>/dev/null || true)"
  fi
  if gh pr merge "${branch}" "--${MILESTONE_MERGE}" --match-head-commit "${head}" >> "${RUN_LOG}" 2>&1; then
    log "merged the pull request of ${milestone} at ${head:0:7} (${MILESTONE_MERGE}): its checks were green"
    notify "autoloop: the pull request for ${milestone} is green and merged (${MILESTONE_MERGE}).${waiting:+ Provisional answers you have not confirmed go with the loop into the next milestone: Q${waiting// /, Q}.}"
    return 0
  fi
  # With a board another loop may have merged its milestone since the last look at the base branch, and this
  # one now conflicts with it: the next pass merges the base branch in, and the new head is merged when green.
  if [[ -n "${BOARD_BRANCH:-}" ]] && git fetch -q "${GIT_REMOTE}" "${BASE_BRANCH}" 2>> "${RUN_LOG}" \
    && ! git merge-base --is-ancestor FETCH_HEAD "${head}"; then
    log "the pull request of ${milestone} at ${head:0:7} was not merged: ${BASE_BRANCH} moved meanwhile; it is merged in first"
    return 1
  fi
  log "gh pr merge failed on the pull request of ${milestone} at ${head:0:7}; waiting for the merge"
  notify "autoloop: CI is green on the pull request for ${milestone} but the loop could not merge it (a required review, the merge method, or a new commit; see kickoff.log). The merge is yours."
  return 1
}

#######################################
# The local gate before the milestone's pull request (LOCAL_GATE_BEFORE_PR=1): LOCAL_GATE runs on the
# finished milestone's head, so that what would fail in CI fails here first. The head it passed on is
# kept in log/local-gate-green; a head that differs from it only by the milestone's archive and
# HISTORY.md (the commit the loop adds before the pull request) is not run again.
# Globals:
#   pr_failing: on a red gate, "fail local-gate <the gate's log>", as wait_for_pr reports it.
# Returns:
#   0 green, 1 red.
#######################################
# shellcheck disable=SC2034
gate_before_pr() {
  local head green gate_log seen="${LOG_DIR}/local-gate-green"
  head="$(git rev-parse HEAD)"
  green="$(cat "${seen}" 2>/dev/null || true)"
  if [[ -n "${green}" ]] && git cat-file -e "${green}^{commit}" 2>/dev/null \
    && git merge-base --is-ancestor "${green}" "${head}" \
    && git diff --quiet "${green}" "${head}" -- . ":(exclude)${AUTOLOOP_REL}/archive" ':(exclude)HISTORY.md' ':(exclude)PROGRESS.md'; then
    return 0
  fi
  log "running the local gate on ${head:0:7} before the pull request: ${LOCAL_GATE}"
  if gate_log="$(run_local_gate)"; then
    echo "${head}" > "${seen}"
    log "local gate green on ${head:0:7} (${gate_log})"
    return 0
  fi
  pr_failing="fail local-gate ${gate_log}"
  return 1
}

#######################################
# Block until the branch's pull request is merged, closed, or a check fails on its head commit.
# Checks are read with gh (buckets pass, fail, pending, skipping, cancel; a cancelled check of a run
# that another run replaced is left out, see live_checks) and only when the pull
# request's head is the local HEAD, so a stale rollup from the previous push is never judged.
# The head is read again on every pass: a commit pushed after the checks went green (a merge of
# the base branch, a fix pushed by hand) is judged like the loop's own push. When the pull
# request's head is ahead of the local HEAD, the branch is fast-forwarded to it first; a head that
# cannot be fast-forwarded to is left alone and only the merge is waited on.
# A pull request without any check is only waited on for the merge. When every failing check is a
# job GitHub refused to start for billing, CI is not relied on: LOCAL_GATE runs once on that head,
# green waits for the merge, red is reported as the check "local-gate" whose link is the gate's log.
# Dependabot's pull requests are looked at on every poll and the base branch is followed; when a
# merge of the base branch moved the head, the branch is pushed and its checks are watched from the start again. The staging
# follows the head too.
# With MILESTONE_MERGE set to a method the loop merges the pull request itself once its head is green
# (the checks, or the local gate when CI was refused), once per head; a merge GitHub refuses (a required
# review, a forbidden method) is told once and the merge is waited for. With ANSWER_MODE=provisional the
# chat is read on every pass: an owner who overrules a provisional answer reopens the milestone.
# Globals:
#   pr_failing: on a failed check, one line per failing check, "<bucket> <name> <link>".
# Returns:
#   0 merged, 1 closed unmerged, 2 a check failed or was cancelled, 3 withdrawn to consider annotations,
#   4 reopened by an overruled provisional answer.
#######################################
# pr_failing is read by kickoff.sh after the call.
# shellcheck disable=SC2034
wait_for_pr() {
  local branch head judged="" state pr_head checks failing green_told=0 empty_polls=0 local_green="" merge_tried=""
  pr_failing=""
  branch="$(git rev-parse --abbrev-ref HEAD)"
  while true; do
    state="$(gh pr view "${branch}" --json state --jq .state 2>/dev/null || echo UNKNOWN)"
    case "${state}" in
      MERGED) return 0 ;;
      CLOSED) return 1 ;;
    esac
    if declare -F poll_answers >/dev/null; then
      poll_answers
      if [[ "$(progress_field STATUS)" != "MILESTONE_DONE" ]]; then
        return 4
      fi
    fi
    head="$(git rev-parse HEAD)"
    check_dependabot_prs
    follow_base_branch
    if [[ "$(git rev-parse HEAD)" != "${head}" ]]; then
      # The base branch was merged in: the new head is judged afresh on the next pass.
      head="$(git rev-parse HEAD)"
      git push -q "${GIT_REMOTE}" "${branch}" >> "${RUN_LOG}" 2>&1 || log "push of ${branch} failed"
      log "pushed ${branch} at ${head:0:7} with ${BASE_BRANCH} merged in; watching its checks again"
      continue
    fi
    pr_head="$(gh pr view "${branch}" --json headRefOid --jq .headRefOid 2>/dev/null || true)"
    head="$(git rev-parse HEAD)"
    if [[ -n "${pr_head}" && "${pr_head}" != "${head}" ]] \
      && git fetch -q "${GIT_REMOTE:-origin}" "${branch}" 2>/dev/null \
      && [[ "$(git rev-parse FETCH_HEAD)" == "${pr_head}" ]] \
      && git merge-base --is-ancestor HEAD FETCH_HEAD \
      && git merge -q --ff-only FETCH_HEAD >/dev/null 2>&1; then
      log "pull request head moved to ${pr_head}; fast-forwarded ${branch} to it"
      head="${pr_head}"
    fi
    staging_sync now
    if [[ "${head}" != "${judged}" ]]; then
      # A new head: its checks are judged afresh and green is told again.
      judged="${head}"
      green_told=0
      empty_polls=0
    fi
    checks=""
    if [[ "${pr_head}" == "${head}" ]]; then
      # gh exits 1 on a failing check and 8 on a pending one; the output is what matters here.
      checks="$(gh pr checks "${branch}" --json name,bucket,link --jq '.[] | "\(.bucket) \(.name) \(.link)"' 2>/dev/null || true)"
      checks="$(live_checks "${checks}")"
    fi
    failing="$(grep -E '^(fail|cancel) ' <<< "${checks}" || true)"
    if [[ -n "${failing}" ]] && billing_refused "${failing}"; then
      # GitHub did not start the jobs (billing): the local gate stands in for CI on this head.
      if [[ "${local_green}" != "${head}" ]]; then
        local gate_log
        log "GitHub refused to start CI on ${head} for billing; running the local gate: ${LOCAL_GATE}"
        if gate_log="$(run_local_gate)"; then
          local_green="${head}"
          log "local gate green on ${branch} at ${head} (${gate_log}); waiting for the merge"
          notify "autoloop: GitHub did not start CI on the pull request for $(progress_field MILESTONE) (billing or spending limit); the local gate is green on ${head:0:7} instead. Waiting for the merge."
          if [[ "${merge_tried}" != "${head}" ]]; then
            merge_tried="${head}"
            ! merge_milestone_pr "${branch}" "${head}" || continue
          fi
        else
          pr_failing="fail local-gate ${gate_log}"
          return 2
        fi
      fi
      sleep "${MERGE_POLL_S}"
      continue
    fi
    if [[ -n "${failing}" ]]; then
      pr_failing="${failing}"
      return 2
    fi
    if [[ -z "${checks}" ]]; then
      empty_polls=$(( empty_polls + 1 ))
      # No check reported yet (the workflow has not started) or none configured: poll fast for a
      # while, then at the merge rate.
      if (( empty_polls < 10 )); then sleep "${CHECK_POLL_S}"; else sleep "${MERGE_POLL_S}"; fi
      continue
    fi
    if grep -qE '^pending ' <<< "${checks}"; then
      sleep "${CHECK_POLL_S}"
      continue
    fi
    if (( ! green_told )); then
      local ids
      ids="$(grep -oE 'runs/[0-9]+' <<< "${checks}" | cut -d/ -f2 | sort -u | paste -sd' ' -)"
      # shellcheck disable=SC2086
      if ! consider_annotations "the pull request" ${ids}; then
        return 3
      fi
      green_told=1
      log "checks green on ${branch} at ${head}; waiting for the merge"
      if [[ "${MILESTONE_MERGE:-wait}" == "wait" ]]; then
        notify "autoloop: CI is green on the pull request for $(progress_field MILESTONE); waiting for the merge."
      fi
    fi
    if [[ "${merge_tried}" != "${head}" ]]; then
      merge_tried="${head}"
      ! merge_milestone_pr "${branch}" "${head}" || continue
    fi
    sleep "${MERGE_POLL_S}"
  done
}

#######################################
# The log of a failed job. A check is red as soon as its job is, but gh hands out a run's log only
# once every job of the run has ended ("run <id> is still in progress; logs will be available when
# it is complete"). So the run is waited for, polled every CHECK_POLL_S for up to CI_LOG_WAIT_S;
# when it still runs after that, or gh gives no log, the job's own log is read from the API, which
# has it from the moment that job ended.
# Arguments:
#   The run id, the job id (may be empty: then only the run's log is tried).
# Outputs:
#   The log on stdout; one line saying that none could be read when both ways fail.
#######################################
failed_job_log() {
  local run_id="$1" job_id="${2:-}" waited=0 status="" text=""
  while :; do
    status="$(gh run view "${run_id}" --json status --jq .status 2>/dev/null || true)"
    if [[ "${status}" == "completed" ]] || (( waited >= CI_LOG_WAIT_S )); then
      break
    fi
    if (( waited == 0 )); then
      log "run ${run_id} is still going; waiting up to ${CI_LOG_WAIT_S} s for it to end before its log is saved" >&2
    fi
    sleep "${CHECK_POLL_S}"
    waited=$(( waited + CHECK_POLL_S ))
  done
  if [[ "${status}" == "completed" ]]; then
    text="$(gh run view "${run_id}" --log-failed 2>&1 || true)"
  fi
  if [[ -z "${text}" || "${text}" == *"is still in progress"* ]] && [[ -n "${job_id}" ]]; then
    text="$(gh api "repos/{owner}/{repo}/actions/jobs/${job_id}/logs" 2>/dev/null || true)"
  fi
  if [[ -z "${text}" || "${text}" == *"is still in progress"* ]]; then
    text="(no log could be read for run ${run_id}${job_id:+, job ${job_id}}; read it from the link above)"
  fi
  printf '%s\n' "${text}"
}

#######################################
# A check failed on the milestone's pull request, so the milestone is not done: save the failed
# job logs under log/ (failed_job_log: once the run has ended, or the job's own log), add a task
# that makes CI green (the implementer and the verifier handle it like any task; the next planning
# run re-runs the acceptance), set STATUS RUNNING, commit PROGRESS.md and notify. After CI_REOPEN_LIMIT such tasks in one milestone the loop blocks with
# a question instead.
# Arguments:
#   The failing check lines from wait_for_pr.
#######################################
reopen_for_ci() {
  local failing="$1" milestone branch sha pr_url logfile run_id job_id count task_id names
  milestone="$(progress_field MILESTONE)"
  branch="$(git rev-parse --abbrev-ref HEAD)"
  sha="$(git rev-parse --short HEAD)"
  pr_url="$(gh pr view "${branch}" --json url --jq .url 2>/dev/null || echo "(unknown)")"
  names="$(awk '{print $2}' <<< "${failing}" | paste -sd, -)"
  logfile="${LOG_DIR}/ci-${milestone}-${sha}.log"
  : > "${logfile}"
  while read -r _bucket _name link; do
    # The local gate's link is a file and names no run: the empty match must not end the loop (pipefail).
    run_id="$(grep -oE 'runs/[0-9]+' <<< "${link}" | head -1 | cut -d/ -f2 || true)"
    if [[ -f "${link}" ]]; then
      # The local gate's own log (CI refused for billing).
      cat "${link}" >> "${logfile}"
    elif [[ -n "${run_id}" ]]; then
      job_id="$(grep -oE 'job/[0-9]+' <<< "${link}" | head -1 | cut -d/ -f2 || true)"
      { echo "# ${link}"; failed_job_log "${run_id}" "${job_id}"; } >> "${logfile}"
    fi
  done <<< "${failing}"

  count="$(grep -cE '^- \[.\] T[^ ]+ Make CI green' "${PROGRESS}" || true)"
  if (( count >= CI_REOPEN_LIMIT )); then
    local next_q
    sed -i.bak '1s/^STATUS: .*/STATUS: BLOCKED/' "${PROGRESS}" && rm -f "${PROGRESS}.bak"
    next_q="$(next_question_id)"
    printf '\n## Q%s (%s): CI is still red on the %s pull request after %d fix tasks; what should the loop do?\nContext: checks %s failed on %s (%s); the failed log is %s.\nProposed: read that log, decide whether the workflow or the code is wrong, answer with the instruction for the next task.\nAnswer:\n' \
      "${next_q}" "$(date -u +%F)" "${milestone}" "${count}" "${names}" "${sha}" "${pr_url}" "${logfile}" >> "${QUESTIONS}"
    git add PROGRESS.md QUESTIONS.md && git commit -q -m "autoloop: blocked, CI red on ${milestone} after ${count} fix tasks" || true
    notify "autoloop: CI still red on ${milestone} after ${count} fix tasks; BLOCKED, question Q${next_q}."
    return 0
  fi

  task_id="$(python3 -I "${HERE}/ci_task.py" "${PROGRESS}" "${milestone}" "${sha}" "${names}" "${pr_url}" "${logfile}" "${CI_FIX_ACCEPTANCE}")"
  git add PROGRESS.md && git commit -q -m "Reopen ${milestone}: CI red on the pull request, ${task_id} makes it green"
  log "CI red on ${milestone} (${names} on ${sha}); reopened with ${task_id}, log ${logfile}"
  notify "autoloop: CI is RED on the pull request for ${milestone} (check ${names}, commit ${sha}); the milestone is not done. Reopened with ${task_id}; the loop fixes it and pushes again. ${pr_url}"
}

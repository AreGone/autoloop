#!/usr/bin/env bash
#
# Several loops on one project (BOARD_BRANCH): the claim on a milestone, taken before anything is built and
# watched between two runs. board.py keeps the board; without BOARD_BRANCH nothing here does anything.
#
# Part of the autoloop core: kickoff.sh sources this file from its own checkout (lib/board.sh) after
# the settings; log, notify, sprintly, progress_field, next_question_id and start_next_milestone are defined
# there and in lib/milestone.sh. Not a program of its own.

#######################################
# Run board.py with the loop's settings.
# Arguments:
#   The board.py command and its arguments.
#######################################
board() {
  env BOARD_BRANCH="${BOARD_BRANCH}" LOOP_NAME="${LOOP_NAME}" BOARD_STALE_H="${BOARD_STALE_H}" \
    BOARD_BEAT_S="${BOARD_BEAT_S}" GIT_REMOTE="${GIT_REMOTE}" BASE_BRANCH="${BASE_BRANCH}" \
    AUTOLOOP_DIR="${AUTOLOOP_DIR}" AUTOLOOP_REPO="${REPO_ROOT}" python3 -I "${HERE}/board.py" "$@"
}

#######################################
# Claim a milestone, or find the claim this loop has. While none is free to start, or the remote does not
# answer, it waits and asks again every MERGE_POLL_S; the reason is told once.
# Arguments:
#   The milestone this checkout already works on, which it must get; empty when any will do.
# Globals:
#   BOARD_MILESTONE: the milestone claimed. BOARD_LAST_QUESTION: the number below its questions' block.
# Returns:
#   0 claimed, 1 no milestone is left, 2 another loop has the one given.
#######################################
# BOARD_LAST_QUESTION is read by write_fresh_questions (lib/milestone.sh).
# shellcheck disable=SC2034
board_take() {
  local keep="$1" line told="" rest
  while true; do
    line="$(board take ${keep:+--keep "${keep}"} --last-question "$(( $(next_question_id) - 1 ))" 2>> "${RUN_LOG}")" \
      || line="unreachable"
    read -r line rest <<< "${line}"
    case "${line}" in
      mine|taken)
        read -r BOARD_MILESTONE BOARD_LAST_QUESTION <<< "${rest}"
        log "board: ${line} ${BOARD_MILESTONE}"
        return 0 ;;
      finished) return 1 ;;
      other)
        log "board: ${rest% *} is claimed by ${rest##* }"
        return 2 ;;
      wait) rest="no milestone is free to start: ${rest}" ;;
      *) rest="the board on ${GIT_REMOTE} cannot be reached; see kickoff.log" ;;
    esac
    if [[ "${rest}" != "${told}" ]]; then
      told="${rest}"
      log "board: ${rest}; asking again every ${MERGE_POLL_S}s"
      notify "autoloop ${LOOP_NAME}: ${rest}. The loop waits and goes on by itself."
      sprintly heartbeat --status sleeping --stage "board" --detail "Waiting: ${rest}."
    fi
    [[ "${line}" != "wait" ]] || board_watch ""
    sleep "${MERGE_POLL_S}"
  done
}

#######################################
# At the start of the loop: claim the milestone the checkout works on, or another one when that is finished
# or this is a fresh clone, switch to it, and keep the claim fresh from a background process of its own.
# Exits 0 when no milestone is left, 3 when another loop has the milestone this checkout works on.
# Globals:
#   board_beat_pid: the background process, stopped by loop_exit.
#######################################
# dry_run is kickoff.sh's, and its loop_exit reads board_beat_pid.
# shellcheck disable=SC2034,SC2154
board_start() {
  local current branch keep="" rc=0
  [[ -n "${BOARD_BRANCH}" ]] || return 0
  if (( dry_run )); then
    log "dry-run: would claim a milestone on the board ${BOARD_BRANCH}"
    return 0
  fi
  current="$(progress_field MILESTONE)"
  branch="$(git rev-parse --abbrev-ref HEAD)"
  [[ "${branch}" != "autoloop/${current}" ]] || keep="${current}"
  board_take "${keep}" || rc=$?
  if (( rc == 1 )); then
    log "board: every milestone is finished or claimed"
    notify "autoloop ${LOOP_NAME}: every milestone of MILESTONES.md is finished or claimed by another loop. Done."
    exit 0
  elif (( rc == 2 )); then
    notify "autoloop ${LOOP_NAME}: this checkout is on ${branch}, but another loop has claimed ${current}; stopped. Release the claim (core/board.py release ${current}) or check out ${BASE_BRANCH} here, then start it again."
    exit 3
  fi
  if [[ "${BOARD_MILESTONE}" != "${current}" || "${branch}" != "autoloop/${current}" ]]; then
    start_next_milestone "${BOARD_MILESTONE}" || exit 3
  fi
  board beat --pid $$ < /dev/null >> "${RUN_LOG}" 2>&1 &
  board_beat_pid=$!
}

#######################################
# Between two runs: stop when this loop's claim is gone (the owner released it), and tell the owner, once,
# of another loop's claim that went silent. A board that cannot be reached changes nothing: the loop goes on
# with the milestone it has. Exits 3 on a lost claim.
# Arguments:
#   The milestone this loop works on; empty when it has none.
#######################################
board_watch() {
  local lines what milestone who seen
  [[ -n "${BOARD_BRANCH}" ]] || return 0
  lines="$(board watch --milestone "$1" 2>> "${RUN_LOG}")" || return 0
  while read -r what milestone who seen; do
    case "${what}" in
      lost)
        log "board: the claim on ${milestone} is gone (now: ${who}); stopping"
        notify "autoloop ${LOOP_NAME}: its claim on ${milestone} is gone (now: ${who}), so it stopped; its work is on the branch autoloop/${milestone} of its own checkout."
        exit 3 ;;
      stale)
        log "board: ${who} has been silent on ${milestone} since ${seen}"
        notify "autoloop: the loop ${who} has ${milestone} and has been silent since ${seen}. Look at its machine. If it is gone, free the milestone: python3 -I ${AUTOLOOP_REL}/core/board.py release ${milestone}" ;;
    esac
  done <<< "${lines}"
}

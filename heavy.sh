#!/usr/bin/env bash
#
# Run a heavy command (a whole suite, a gate, a build that takes every core) under the lock the loops of
# one machine share, so that two of them do not run such commands at once and fail each other's timing
# tests. Usage, from a project's Makefile or script: tools/autoloop/core/heavy.sh <command> [arguments].
#
# The lock is the file AUTOLOOP_HOST_LOCK names (the wrapper sets it from HOST_LOCK in autoloop.env for
# everything a run starts). Without it, without flock, or inside a command that already holds it, the
# command just runs: in CI and on a developer's machine this script changes nothing. A lock that is still
# held after AUTOLOOP_HOST_LOCK_WAIT_S seconds (1800) is not waited for any longer: the command runs
# without it and says so, because a suite that runs slowly is better than a run that waits for ever.
# The command's exit status is this script's.

set -u

if (( $# == 0 )); then
  echo "usage: $0 <command> [arguments]" >&2
  exit 2
fi
readonly LOCK="${AUTOLOOP_HOST_LOCK:-}"
if [[ -z "${LOCK}" || -n "${AUTOLOOP_HOST_LOCK_HELD:-}" ]] || ! command -v flock >/dev/null 2>&1; then
  exec "$@"
fi
# 201: flock's own status for a lock it did not get in time, which no command here is expected to return.
rc=0
AUTOLOOP_HOST_LOCK_HELD=1 flock -o -w "${AUTOLOOP_HOST_LOCK_WAIT_S:-1800}" -E 201 "${LOCK}" "$@" || rc=$?
if (( rc == 201 )); then
  echo "heavy.sh: ${LOCK} was still held after ${AUTOLOOP_HOST_LOCK_WAIT_S:-1800}s; running without it: $*" >&2
  AUTOLOOP_HOST_LOCK_HELD=1 exec "$@"
fi
exit "${rc}"

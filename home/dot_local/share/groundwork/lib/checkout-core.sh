#!/usr/bin/env bash
# bash 3.2+ (stock macOS). Check out the pinned core submodule before anything
# reads core/browser/brave.json. `git submodule update --init` follows the
# parent gitlink. It does not follow core's branch.
# A tree with no Git checkout, or no core submodule, is left unchanged.
set -euo pipefail

if [[ $# -ne 1 || -z "${1:-}" ]]; then
  echo "usage: checkout-core.sh <working-tree>" >&2
  exit 64
fi

root="$1"
if [[ "$(basename "$root")" == "home" && -f "$(dirname "$root")/.gitmodules" ]]; then
  root="$(dirname "$root")"
fi

if [[ ! -e "$root/.git" || ! -f "$root/.gitmodules" ]]; then
  exit 0
fi

if ! git -C "$root" config -f "$root/.gitmodules" --get submodule.core.path >/dev/null 2>&1; then
  exit 0
fi

deadline="${GROUNDWORK_CORE_CHECKOUT_DEADLINE_SECONDS:-120}"
if [[ ! "$deadline" =~ ^[0-9]+$ || "$deadline" -lt 1 || "$deadline" -gt 600 ]]; then
  echo "Groundwork: the core checkout deadline must be an integer from 1 through 600 seconds." >&2
  exit 64
fi

marker="$(mktemp)"
child_pid=""
child_pgid=""

stop_child_group() {
  local grace=0
  if [[ -n "$child_pgid" ]]; then
    kill -TERM -- "-$child_pgid" 2>/dev/null || true
    while kill -0 -- "-$child_pgid" 2>/dev/null && ((grace < 10)); do
      sleep 0.1
      grace=$((grace + 1))
    done
    # Freeze the entire group before SIGKILL so no member can fork out of the kill wave.
    kill -STOP -- "-$child_pgid" 2>/dev/null || true
    kill -KILL -- "-$child_pgid" 2>/dev/null || true
  elif [[ -n "$child_pid" ]]; then
    kill -TERM "$child_pid" 2>/dev/null || true
    kill -STOP "$child_pid" 2>/dev/null || true
    kill -KILL "$child_pid" 2>/dev/null || true
  fi
}

finish() {
  if [[ -n "$child_pid" ]]; then
    stop_child_group
    wait "$child_pid" 2>/dev/null || true
    child_pid=""
    child_pgid=""
  fi
  if [[ -n "$marker" ]]; then
    rm -f -- "$marker"
    marker=""
  fi
}

trap finish EXIT
trap 'finish; exit 129' HUP
trap 'finish; exit 130' INT
trap 'finish; exit 143' TERM

# git's own stderr is the progress. The wait stays in this process: a background
# sleeper would outlive the checkout and fail the validator's process-group check.
# The poll is short so an already-checked-out core does not add a second to
# every update. The deadline is a failure, not a slow success.
monitor_was_on=0
case "$-" in
  *m*) monitor_was_on=1 ;;
esac
set -m
GIT_TERMINAL_PROMPT=0 git -C "$root" submodule update --init -- core </dev/null &
child_pid=$!
child_pgid="$child_pid"
if [[ "$monitor_was_on" -eq 1 ]]; then
  set -m
else
  set +m
fi
started="$(date +%s)"
while kill -0 "$child_pid" 2>/dev/null; do
  now="$(date +%s)"
  if [[ $((now - started)) -ge "$deadline" ]]; then
    printf 'timed-out\n' >"$marker"
    stop_child_group
    break
  fi
  sleep 0.1
done
status=0
wait "$child_pid" || status=$?
child_pid=""
child_pgid=""

if [[ -s "$marker" ]]; then
  echo "Groundwork: checking out core exceeded its ${deadline}s deadline." >&2
  finish
  exit 124
fi
finish
exit "$status"

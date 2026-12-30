# shellcheck shell=bash
# Steps for macOS, Linux, and WSL2, sourced by core/disk-cleanup/disk-cleanup.sh.
# The step API is in core/disk-cleanup/README.md. Ownership of each step, and why
# it is automatic or asks first, is in specs/storage-hygiene.md.
# shellcheck disable=SC2034,SC2154,SC2317,SC2329 # The runner calls these and owns dc_*.

if [[ "$(uname -s)" == Darwin ]]; then
  dc_tidy_on_mac=1
  DC_TRASH_DIR="$HOME/.Trash"
else
  dc_tidy_on_mac=0
  DC_TRASH_DIR="$HOME/.local/share/Trash"
  DC_TRASH_LAYOUT=freedesktop
fi
DC_LOW_SPACE_HINT="groundwork-disk-clean frees tool-owned space, and largest ~ finds the rest."

dc_adapter_steps() {
  # The exact commands these steps run. The helper refuses anything else.
  dc_allow_command sudo -n apt-get clean
  dc_allow_command xcrun simctl delete unavailable
  dc_allow_command_prefix xcrun simctl runtime delete
  dc_step auto any brew-cache "Homebrew"
  if [[ "$dc_tidy_on_mac" -eq 0 ]] && command -v apt-get >/dev/null 2>&1; then
    dc_step auto tool apt-cache "apt cache"
  fi
  dc_step auto tool npm-cache "npm cache"
  dc_step auto tool mise-cache "mise cache"
  dc_step auto tool docker-build-cache "Docker build cache"
  dc_step auto any t3-scratch "T3 Code scratch"
  if [[ "$dc_tidy_on_mac" -eq 1 ]]; then
    dc_step auto tool simulators-unavailable "Unavailable simulators"
  fi
  dc_step ask tool docker-images "Unused Docker images"
  if [[ "$dc_tidy_on_mac" -eq 1 ]]; then
    dc_step ask tool simulator-runtimes "Older simulator runtimes"
  fi
  dc_step ask any trash "Trash"
}

# Act on the npm the user works with, as groundwork-cleanup does.
dc_adapter_prepare() {
  dc_prefer_mise_tool npm
}

dc_adapter_report_paths() {
  [[ "$dc_tidy_on_mac" -eq 1 ]] || return 0
  dc_report_path "iPhone backups" "$HOME/Library/Application Support/MobileSync/Backup" \
    "Finder manages these; cleanup never touches them."
}

# Prompts never hold the machine lock: the runner takes it only around changes.
dc_adapter_lock_acquire() {
  local lock_lib="$HOME/.local/lib/groundwork/update-lock.sh"
  if [[ ! -r "$lock_lib" ]]; then
    echo "    The update lock helper is missing: $lock_lib" >&2
    return 1
  fi
  # shellcheck source=/dev/null
  source "$lock_lib"
  groundwork_lock_acquire "groundwork-disk-tidy"
}

# The next acquire in this process must not read this one as an inherited lock.
dc_adapter_lock_release() {
  groundwork_lock_release || true
  unset GROUNDWORK_UPDATE_LOCK_HELD GROUNDWORK_UPDATE_LOCK_TOKEN
}

# ---- Homebrew: groundwork-cleanup owns it ----------------------------------------

dc_plan_brew_cache() {
  local status=0 amount
  if ! command -v brew >/dev/null 2>&1; then
    DC_PLAN_STATE="nothing"
    DC_PLAN_TEXT="Homebrew is not installed"
    return 0
  fi
  DC_PLAN_STATE="elsewhere"
  DC_PLAN_TEXT="update-all runs brew autoremove and brew cleanup --prune=all through groundwork-cleanup."
  [[ "$dc_mode" == dry-run ]] || return 0
  dc_query "brew cleanup --dry-run" brew cleanup --prune=all --dry-run || status=$?
  if [[ "$status" -ne 0 ]]; then
    DC_PLAN_TEXT="$DC_PLAN_TEXT Its dry run did not finish, so its size is unknown."
    return 0
  fi
  amount="$(sed -n 's/^==> This operation would free approximately \(.*\) of disk space\.$/\1/p' "$dc_output" \
    | tail -n 1 | dc_clean_text)"
  if [[ -n "$amount" ]]; then
    DC_PLAN_TEXT="$DC_PLAN_TEXT It would free about $amount."
  else
    DC_PLAN_TEXT="$DC_PLAN_TEXT It has nothing to free right now."
  fi
}

dc_act_brew_cache() {
  return 0
}

# ---- apt: Linux and WSL2 ---------------------------------------------------------

dc_plan_apt_cache() {
  local status=0 kib size
  dc_query "list apt cache" find /var/cache/apt/archives -maxdepth 1 -type f -name '*.deb' -printf '%k\n' || status=$?
  if [[ "$status" -ne 0 ]]; then
    DC_PLAN_TEXT="the apt cache could not be read"
    return 0
  fi
  kib="$(LC_ALL=C awk '{ sum += $1 } END { printf "%.0f", sum + 0 }' "$dc_output")"
  if [[ "$kib" -eq 0 ]]; then
    DC_PLAN_STATE="nothing"
    DC_PLAN_TEXT="the apt cache is empty"
    return 0
  fi
  size="$(dc_format_kib "$kib")"
  status=0
  dc_sudo_active || status=$?
  if [[ "$status" -ne 0 ]]; then
    DC_PLAN_TEXT="$size of downloaded packages, but clearing them needs administrator permission and cleanup never asks for it. To clear them: sudo apt-get clean"
    return 0
  fi
  DC_PLAN_STATE="ready"
  DC_PLAN_TEXT="$size of downloaded packages; apt downloads them again when needed."
  DC_PLAN_COMMAND="sudo -n apt-get clean"
}

dc_act_apt_cache() {
  dc_mutate "apt-get clean" sudo -n apt-get clean
}

# ---- Simulators: Mac -------------------------------------------------------------

dc_simctl_verified=0
dc_simctl_unavailable_reason=""

dc_simctl_usable() {
  local status=0
  if [[ -n "$dc_simctl_unavailable_reason" ]]; then
    DC_PLAN_TEXT="$dc_simctl_unavailable_reason"
    return 1
  fi
  if [[ "$dc_simctl_verified" -eq 1 ]]; then
    return 0
  fi
  if ! command -v xcrun >/dev/null 2>&1; then
    dc_simctl_unavailable_reason="Xcode's command line tools are not installed"
    DC_PLAN_TEXT="$dc_simctl_unavailable_reason"
    return 1
  fi
  dc_query "find simctl" xcrun --find simctl || status=$?
  if [[ "$status" -ne 0 ]]; then
    dc_simctl_unavailable_reason="Xcode's simctl is not installed"
    DC_PLAN_TEXT="$dc_simctl_unavailable_reason"
    return 1
  fi
  if command -v xcodebuild >/dev/null 2>&1; then
    status=0
    dc_query "check Xcode first launch" xcodebuild -checkFirstLaunchStatus || status=$?
    if [[ "$status" -ne 0 ]]; then
      dc_simctl_unavailable_reason="Xcode needs first-launch setup: sudo xcodebuild -runFirstLaunch"
      DC_PLAN_TEXT="$dc_simctl_unavailable_reason"
      return 1
    fi
  fi
  if ! command -v jq >/dev/null 2>&1; then
    dc_simctl_unavailable_reason="jq is required to read simctl's list"
    DC_PLAN_TEXT="$dc_simctl_unavailable_reason"
    return 1
  fi
  dc_simctl_verified=1
}

dc_plan_simulators_unavailable() {
  local status=0 count
  dc_simctl_usable || return 0
  # simctl's "unavailable" search term only matches text, so read the field.
  dc_query "list simulators" xcrun simctl list --json devices || status=$?
  if [[ "$status" -ne 0 ]]; then
    if [[ "$status" -eq 124 ]]; then
      dc_simctl_unavailable_reason="simctl timed out earlier in this run"
      DC_PLAN_TEXT="simctl timed out listing its devices"
    else
      dc_simctl_unavailable_reason="simctl failed earlier in this run"
      DC_PLAN_TEXT="simctl could not list its devices"
    fi
    return 0
  fi
  if ! count="$(jq -e '[.devices[][] | select(.isAvailable == false)] | length' "$dc_output" 2>/dev/null)" \
    || [[ ! "$count" =~ ^[0-9]+$ ]]; then
    DC_PLAN_TEXT="simctl returned a device list that could not be read"
    return 0
  fi
  if [[ "$count" -eq 0 ]]; then
    DC_PLAN_STATE="nothing"
    DC_PLAN_TEXT="no simulator is unavailable"
    return 0
  fi
  DC_PLAN_STATE="ready"
  DC_PLAN_TEXT="$count simulator(s) that no installed Xcode can run."
  DC_PLAN_COMMAND="xcrun simctl delete unavailable"
}

dc_act_simulators_unavailable() {
  dc_mutate "simctl delete unavailable" xcrun simctl delete unavailable
}

# Candidates: deletable, ready runtimes older than the newest ready runtime of the
# same platform. Versions compare as numbers, so 18.10 is newer than 18.9.
# shellcheck disable=SC2016 # These are jq variables, not shell ones.
dc_runtimes_filter='
  if type == "object" then . else error("not a runtime list") end
  | [to_entries[].value | select(.state == "Ready")]
  | group_by(.platformIdentifier)[]
  | (map(.version | split(".") | map(tonumber)) | max) as $newest
  | .[]
  | select(.deletable == true)
  | select((.version | split(".") | map(tonumber)) < $newest)
  | [.identifier, (.runtimeIdentifier | split(".") | last | split("-") | first), .version, (.sizeBytes // 0)]
  | @tsv'

dc_plan_simulator_runtimes() {
  local status=0 count kib size names
  dc_simctl_usable || return 0
  dc_query "list simulator runtimes" xcrun simctl runtime list --json || status=$?
  if [[ "$status" -ne 0 ]]; then
    if [[ "$status" -eq 124 ]]; then
      dc_simctl_unavailable_reason="simctl timed out earlier in this run"
      DC_PLAN_TEXT="simctl timed out listing its runtimes"
    else
      dc_simctl_unavailable_reason="simctl failed earlier in this run"
      DC_PLAN_TEXT="simctl could not list its runtimes"
    fi
    return 0
  fi
  dc_tidy_runtimes="$dc_work/runtimes.tsv"
  if ! jq -r "$dc_runtimes_filter" "$dc_output" >"$dc_tidy_runtimes" 2>/dev/null \
    || LC_ALL=C awk -F '\t' 'NF != 4 || $1 !~ /^[A-Za-z0-9][A-Za-z0-9-]*$/ || $4 !~ /^[0-9]+$/ { bad = 1 } END { exit !bad }' "$dc_tidy_runtimes"; then
    DC_PLAN_TEXT="simctl returned a runtime list that could not be read"
    return 0
  fi
  count="$(awk 'END { print NR + 0 }' "$dc_tidy_runtimes")"
  if [[ "$count" -eq 0 ]]; then
    DC_PLAN_STATE="nothing"
    DC_PLAN_TEXT="only the newest runtime per platform is installed"
    return 0
  fi
  kib="$(LC_ALL=C awk -F '\t' '{ sum += $4 } END { printf "%.0f", sum / 1024 }' "$dc_tidy_runtimes")"
  size="$(dc_format_kib "$kib")"
  names="$(LC_ALL=C awk -F '\t' '{ printf "%s%s %s", (NR > 1 ? ", " : ""), $2, $3 }' "$dc_tidy_runtimes" | dc_clean_text)"
  DC_PLAN_STATE="ready"
  DC_PLAN_TEXT="$count older runtime(s), $size: $names."
  DC_PLAN_COMMAND="xcrun simctl runtime delete IDENTIFIER, for each one listed"
  DC_PLAN_QUESTION="Delete $count older simulator runtime(s), $size: $names? The newest per platform stays, and Xcode can download others again."
  DC_PLAN_KEY="$({
    printf '%s\n' "$size"
    LC_ALL=C sort "$dc_tidy_runtimes"
  } | cksum)"
}

dc_act_simulator_runtimes() {
  local identifier status=0 result failed=0 removed=0
  # The list is on its own descriptor: dc_mutate's children never read it.
  while IFS=$'\t' read -r identifier _ _ _ <&3; do
    result=0
    dc_mutate "simctl runtime delete" xcrun simctl runtime delete "$identifier" || result=$?
    if [[ "$result" -eq 0 ]]; then
      removed=$((removed + 1))
    else
      failed=$((failed + 1))
      status="$result"
    fi
  done 3<"$dc_tidy_runtimes"
  DC_ACT_TEXT="Removed $removed runtime(s)."
  if [[ "$failed" -gt 0 ]]; then
    printf '    %s runtime(s) could not be removed.\n' "$failed"
    return "$status"
  fi
}

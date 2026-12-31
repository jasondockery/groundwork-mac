# shellcheck shell=bash
# Read-only command resolution facts; installation receipts do not prove PATH.

gw_cli_bounded() {
  local supervisor
  supervisor="$(command -v timeout || command -v gtimeout || true)"
  [[ -n "$supervisor" ]] || return 69
  "$supervisor" --kill-after=1s 5 "$@"
}

gw_cli_resolve() {
  local path="$1" target count=0 directory
  [[ "$path" == /* && "$path" != *[[:cntrl:]]* ]] || return 1
  while [[ "$count" -lt 20 ]]; do
    directory="$(cd -P -- "$(dirname -- "$path")" 2>/dev/null && pwd -P)" || return 1
    path="$directory/$(basename -- "$path")"
    if [[ ! -L "$path" ]]; then
      [[ -x "$path" && -f "$path" ]] || return 1
      printf '%s\n' "$path"
      return 0
    fi
    target="$(readlink -- "$path")" || return 1
    case "$target" in /*) path="$target" ;; *) path="$directory/$target" ;; esac
    count=$((count + 1))
  done
  return 1
}

gw_cli_version() {
  local output version
  output="$(gw_cli_bounded "$1" --version 2>/dev/null)" || return 1
  read -r version _ <<<"$output"
  [[ "$version" =~ ^[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}$ ]] || return 1
  printf '%s\n' "$version"
}

gw_cli_version_older() {
  local left="$1" right="$2" la lb lc ra rb rc
  IFS=. read -r la lb lc <<<"$left"
  IFS=. read -r ra rb rc <<<"$right"
  ((10#$la < 10#$ra)) && return 0
  ((10#$la == 10#$ra)) || return 1
  ((10#$lb < 10#$rb)) && return 0
  ((10#$lb == 10#$rb)) || return 1
  ((10#$lc < 10#$rc))
}

gw_claude_ownership_report() {
  local brew_bin prefix managed managed_real effective effective_real
  local managed_version effective_version owner
  effective="$(command -v claude || true)"
  if [[ -z "$effective" ]]; then
    echo 'Claude Code: no effective claude command; no installed-version claim.'
    return 0
  fi
  printf 'Claude Code effective command: %s\n' "$effective"
  effective_real="$(gw_cli_resolve "$effective")" || {
    echo 'Claude Code warning: effective executable ownership is unknown.'
    return 0
  }
  printf 'Claude Code resolved executable: %s\n' "$effective_real"
  owner='manual or separately managed'
  if [[ "$effective" == "$HOME/.local/bin/claude" && "$effective_real" == "$HOME/.local/share/claude/versions/"* ]]; then
    owner='native installer'
  fi
  effective_version="$(gw_cli_version "$effective")" || effective_version=unknown
  brew_bin="${GROUNDWORK_BREW_BIN:-}"
  [[ -n "$brew_bin" ]] || brew_bin="$(command -v brew || true)"
  prefix="$(gw_cli_bounded "$brew_bin" --prefix 2>/dev/null)" || prefix=''
  if [[ "$prefix" != /* || "$prefix" == *[[:cntrl:]]* ]]; then
    printf 'Claude Code effective version: %s (owner: %s)\n' "$effective_version" "$owner"
    echo 'Claude Code warning: Homebrew prefix unavailable; freshness comparison is unknown.'
    return 0
  fi
  managed="$prefix/bin/claude"
  managed_real="$(gw_cli_resolve "$managed")" || managed_real=''
  case "$managed_real" in
    "$prefix/Caskroom/claude-code@latest/"*) ;;
    *)
      printf 'Claude Code effective version: %s (owner: %s)\n' "$effective_version" "$owner"
      echo 'Claude Code: selected Homebrew installation is unavailable or has unknown ownership; no freshness claim.'
      return 0
      ;;
  esac
  if [[ "$effective_real" == "$managed_real" ]]; then owner=Homebrew; fi
  printf 'Claude Code effective version: %s (owner: %s)\n' "$effective_version" "$owner"
  managed_version="$(gw_cli_version "$managed")" || managed_version=unknown
  printf 'Claude Code Homebrew command: %s (version: %s)\n' "$managed" "$managed_version"
  if [[ "$effective_real" == "$managed_real" ]]; then
    echo 'Claude Code: effective command is the selected Homebrew installation.'
  elif [[ "$effective_version" == unknown || "$managed_version" == unknown ]]; then
    echo 'Claude Code warning: a separate command shadows Homebrew; version comparison is unknown.'
  elif gw_cli_version_older "$effective_version" "$managed_version"; then
    echo 'Claude Code warning: an older command shadows the newer Homebrew installation.'
    echo 'Review ownership and reversible recovery: groundwork-help Claude'
  else
    echo 'Claude Code: a separate command shadows Homebrew and is at least its observed version.'
    echo 'Separate updater ownership remains deliberate; no installation or PATH was changed.'
  fi
  return 0
}

# Groundwork's claude_code_owner names which installation should own `claude`.
# Two copies are not a failure: report the chosen owner and how to remove the
# other one, and never change either installation here.
gw_claude_dual_install_report() {
  local owner="${1:-homebrew}" native="$HOME/.local/bin/claude" brew_bin prefix
  local managed managed_real native_version managed_version chosen
  case "$owner" in homebrew | native) ;; *) owner=homebrew ;; esac
  [[ -e "$native" || -L "$native" ]] || return 0
  brew_bin="${GROUNDWORK_BREW_BIN:-}"
  [[ -n "$brew_bin" ]] || brew_bin="$(command -v brew || true)"
  [[ -n "$brew_bin" ]] || return 0
  prefix="$(gw_cli_bounded "$brew_bin" --prefix 2>/dev/null)" || return 0
  [[ "$prefix" == /* && "$prefix" != *[[:cntrl:]]* ]] || return 0
  managed="$prefix/bin/claude"
  managed_real="$(gw_cli_resolve "$managed")" || return 0
  case "$managed_real" in "$prefix/Caskroom/claude-code@latest/"*) ;; *) return 0 ;; esac
  # A ~/.local/bin/claude link into the cask is the same copy, not a second one.
  [[ "$(gw_cli_resolve "$native" || true)" != "$managed_real" ]] || return 0
  native_version="$(gw_cli_version "$native")" || native_version=unknown
  managed_version="$(gw_cli_version "$managed")" || managed_version=unknown
  printf 'Claude Code warning: two copies are installed: native %s (version %s) and Homebrew claude-code@latest %s (version %s).\n' \
    "$native" "$native_version" "$managed" "$managed_version"
  chosen="$managed"
  if [[ "$owner" == native ]]; then
    chosen="$native"
    echo 'Claude Code chosen owner: native (claude_code_owner = "native"; change it with groundwork-configure).'
    echo 'Remove the Homebrew copy: brew uninstall --cask claude-code@latest'
  else
    echo 'Claude Code chosen owner: homebrew (claude_code_owner = "homebrew"; change it with groundwork-configure).'
    echo 'Remove the native copy, with a private rollback backup: groundwork-claude-owner homebrew --yes'
  fi
  printf 'Point the T3 Code Claude provider Binary path at the chosen owner: %s\n' "$chosen"
  return 0
}

# Read a T3 CLI version token from `t3 --version` (e.g.
# `t3 v0.1.19-nightly.20261230.7045`). Accepts only a bounded semver-like token
# so callers fall back to unknown and never print control sequences.
gw_t3_cli_version() {
  local output first_line word candidate
  local -a words=()
  local version_re='^[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}(-[A-Za-z0-9._+-]{1,64})?$'
  output="$(gw_cli_bounded "$1" --version 2>/dev/null)" || return 1
  IFS= read -r first_line <<<"$output"
  IFS=$' \t' read -r -a words <<<"$first_line"
  for word in ${words[@]+"${words[@]}"}; do
    candidate="${word#v}"
    if [[ "$candidate" =~ $version_re ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

# Report only: detect a second `t3` command in Homebrew's bin directory
# alongside Groundwork's standalone CLI (~/.local/bin/t3). Never modifies or
# deletes either file.
gw_t3_dual_install_report() {
  local standalone_dir t3_home standalone brew_bin prefix brew_t3
  local standalone_real brew_real standalone_version brew_version
  local raw_target target_path target_parent target_norm
  local t3_home_expected t3_home_real t3_home_real_expected is_desktop_symlink=0

  standalone_dir="${T3CODE_INSTALL_BIN_DIR:-}"
  if [[ "$standalone_dir" != /* || "$standalone_dir" == *[[:cntrl:]]* ]]; then
    standalone_dir="$HOME/.local/bin"
  fi
  standalone="$standalone_dir/t3"
  [[ -e "$standalone" || -L "$standalone" ]] || return 0

  t3_home="${T3CODE_HOME:-}"
  if [[ "$t3_home" != /* || "$t3_home" == *[[:cntrl:]]* ]]; then
    t3_home="$HOME/.t3"
  fi

  brew_bin="${GROUNDWORK_BREW_BIN:-}"
  [[ -n "$brew_bin" ]] || brew_bin="$(command -v brew || true)"
  [[ -n "$brew_bin" ]] || return 0
  prefix="$(gw_cli_bounded "$brew_bin" --prefix 2>/dev/null)" || return 0
  [[ "$prefix" == /* && "$prefix" != *[[:cntrl:]]* ]] || return 0
  brew_t3="$prefix/bin/t3"
  [[ -e "$brew_t3" || -L "$brew_t3" ]] || return 0

  standalone_real="$(gw_cli_resolve "$standalone" || true)"
  brew_real="$(gw_cli_resolve "$brew_t3" || true)"
  if [[ -n "$standalone_real" && "$standalone_real" == "$brew_real" ]]; then
    return 0
  fi

  standalone_version="$(gw_t3_cli_version "$standalone")" || standalone_version=unknown
  brew_version="$(gw_t3_cli_version "$brew_t3")" || brew_version=unknown

  t3_home_expected="${t3_home%/}/bin/t3"
  t3_home_real="$(cd -P -- "$t3_home" 2>/dev/null && pwd -P || true)"
  t3_home_real_expected="${t3_home_real:+${t3_home_real%/}/bin/t3}"

  if [[ -L "$brew_t3" ]]; then
    raw_target="$(readlink -- "$brew_t3" 2>/dev/null || true)"
    if [[ -n "$raw_target" && ! "$raw_target" =~ [[:cntrl:]] ]]; then
      target_path="$raw_target"
      if [[ "$target_path" != /* ]]; then
        target_path="$prefix/bin/$target_path"
      fi
      target_parent="$(cd -P -- "$(dirname -- "$target_path")" 2>/dev/null && pwd -P || true)"
      target_norm="${target_parent:+${target_parent%/}/$(basename -- "$target_path")}"
      if [[ "$target_path" == "$t3_home_expected" ]] \
        || [[ -n "$target_norm" && ("$target_norm" == "$t3_home_expected" || (-n "$t3_home_real_expected" && "$target_norm" == "$t3_home_real_expected")) ]]; then
        is_desktop_symlink=1
      fi
    fi
    if [[ "$is_desktop_symlink" -eq 0 && -n "$brew_real" ]] \
      && [[ "$brew_real" == "$t3_home_expected" || (-n "$t3_home_real_expected" && "$brew_real" == "$t3_home_real_expected") ]]; then
      is_desktop_symlink=1
    fi
  fi

  if [[ "$is_desktop_symlink" -eq 1 ]]; then
    printf 'T3 Code warning: two t3 commands are installed: standalone %s (version %s) and %s (version %s, desktop PATH symlink to %s/bin/t3).\n' \
      "$standalone" "$standalone_version" "$brew_t3" "$brew_version" "${t3_home%/}"
  else
    printf 'T3 Code warning: two t3 commands are installed: standalone %s (version %s) and %s (version %s).\n' \
      "$standalone" "$standalone_version" "$brew_t3" "$brew_version"
  fi
  printf 'T3 Code chosen CLI owner: %s (Groundwork standalone CLI installer; Homebrew t3-code@nightly manages only the desktop .app bundle).\n' \
    "$standalone"
  if [[ "$is_desktop_symlink" -eq 1 ]]; then
    printf 'Optional cleanup to keep a single t3 on PATH: rm %s\n' "$brew_t3"
  else
    printf 'Inspect %s before removing it manually; Groundwork never deletes it automatically.\n' "$brew_t3"
  fi
  return 0
}

# The first executable named $1 in the colon-separated directory list $2.
gw_cli_path_lookup() {
  local name="$1" directory directories=()
  IFS=: read -r -a directories <<<"$2"
  for directory in ${directories[@]+"${directories[@]}"}; do
    [[ "$directory" == /* ]] || continue
    if [[ -f "$directory/$name" && -x "$directory/$name" ]]; then
      printf '%s\n' "$directory/$name"
      return 0
    fi
  done
  return 1
}

# Report only: which claude T3 Code would start, and whether a Claude provider
# Binary path names a missing file. T3's settings are never written.
#
# What this relies on, from T3 Code's documentation and source (2026-11):
# - The server's settings live in settings.json in its userdata directory
#   (documented), under ${T3CODE_HOME:-~/.t3} (the documented default). With
#   no file, every setting is at its default.
# - A Claude instance is providerInstances.<id> with driver "claudeAgent"; its
#   Binary path is config.binaryPath, default "claude", and ~ expands to HOME.
#   That shape comes from source, not a documented format, and has changed
#   before, so an unrecognized file is reported as unknown, never guessed at.
# - The desktop app reads PATH from "$SHELL -ilc" and puts it ahead of its
#   own inherited PATH, so a bare name resolves on that login-shell PATH.
# jq extracts only each Claude instance id and its binaryPath; no other field
# (environment variables, secrets) is read or printed.
gw_t3_claude_report() {
  local owner="${1:-homebrew}" native="$HOME/.local/bin/claude" t3_home settings
  local jq_bin entries login_shell output login_path="" brew_bin prefix
  local homebrew_claude="/opt/homebrew/bin/claude" id setting where resolved real
  case "$owner" in homebrew | native) ;; *) owner=homebrew ;; esac
  t3_home="${T3CODE_HOME:-}"
  [[ "$t3_home" == /* && "$t3_home" != *[[:cntrl:]]* ]] || t3_home="$HOME/.t3"
  if [[ ! -d "$t3_home" ]]; then
    echo "T3 Code: $t3_home not found; Claude resolution not checked."
    return 0
  fi
  settings="$t3_home/userdata/settings.json"
  brew_bin="${GROUNDWORK_BREW_BIN:-}"
  [[ -n "$brew_bin" ]] || brew_bin="$(command -v brew || true)"
  if [[ -n "$brew_bin" ]] && prefix="$(gw_cli_bounded "$brew_bin" --prefix 2>/dev/null)" \
    && [[ "$prefix" == /* && "$prefix" != *[[:cntrl:]]* ]]; then
    homebrew_claude="$prefix/bin/claude"
  fi
  entries=""
  if [[ -e "$settings" ]]; then
    jq_bin="$(command -v jq || true)"
    if [[ -z "$jq_bin" ]]; then
      echo "T3 Code warning: jq is unavailable, so the Claude Binary path in $settings was not read."
      return 0
    fi
    # One TSV row per Claude instance: its id, "ok" or "unsafe", then
    # binaryPath ("" when unset). A value with a control, format or other
    # non-printable character, or a backslash, is withheld so a crafted path
    # cannot write terminal escapes into the report.
    # shellcheck disable=SC2016 # $config is jq syntax, not a shell expansion.
    if ! entries="$("$jq_bin" -r '
        if type == "object" and ((.providerInstances // {}) | type) == "object" then
          (.providerInstances // {}) | to_entries[]
          | select((.value | type) == "object" and .value.driver == "claudeAgent")
          | (.value.config // {}) as $config
          | if ($config | type) == "object" and (($config.binaryPath // "") | type) == "string"
            then ($config.binaryPath // "") as $path
              | if ($path | test("[\\p{C}\\\\]")) then [.key, "unsafe", ""] else [.key, "ok", $path] end
              | @tsv
            else error("unrecognized") end
        else error("unrecognized") end' "$settings" 2>/dev/null)"; then
      echo "T3 Code warning: $settings is not in a format Groundwork recognizes, so the Claude Binary path was not checked."
      echo "Check it in T3 Code: Settings > Providers > Claude > Binary path."
      return 0
    fi
  fi
  # No Claude entry means the built-in instance with every default.
  [[ -n "$entries" ]] || entries="claudeAgent"$'\tok\t'
  login_shell="${SHELL:-}"
  [[ "$login_shell" == /* && -x "$login_shell" ]] || login_shell="$(command -v zsh || true)"
  # shellcheck disable=SC2016 # The login shell expands $PATH, not this one.
  if [[ -n "$login_shell" ]] \
    && output="$(gw_cli_bounded "$login_shell" -ilc 'printf "\nGROUNDWORK_T3_PATH=%s\n" "$PATH"' </dev/null 2>/dev/null)"; then
    login_path="$(printf '%s\n' "$output" | sed -n 's/^GROUNDWORK_T3_PATH=//p' | tail -n 1)"
  fi
  while IFS=$'\t' read -r id state setting; do
    if [[ ! "$id" =~ ^[A-Za-z0-9_.-]+$ ]]; then
      echo "T3 Code warning: a Claude instance in $settings has an id Groundwork cannot print safely; check Settings > Providers."
      continue
    fi
    if [[ "$state" != ok || "$setting" == *[[:cntrl:]]* ]]; then
      printf 'T3 Code warning: Claude instance %s has a Binary path with non-printable characters; it is not shown. Check Settings > Providers > %s.\n' "$id" "$id"
      continue
    fi
    where="providerInstances.$id.config.binaryPath in $settings"
    # T3 Code expands a leading ~ in Binary path; match it on this literal value.
    # shellcheck disable=SC2088
    case "$setting" in "") setting=claude ;; "~") setting="$HOME" ;; "~/"*) setting="$HOME/${setting#\~/}" ;; esac
    case "$setting" in
      /*)
        if [[ ! -f "$setting" || ! -x "$setting" ]]; then
          printf 'T3 Code warning: Claude instance %s has Binary path %s, which no longer exists or is not executable.\n' "$id" "$setting"
          printf 'In T3 Code, open Settings > Providers > %s and clear Binary path, or set it to %s (%s).\n' "$id" "$homebrew_claude" "$where"
          continue
        fi
        resolved="$setting"
        ;;
      */*)
        printf 'T3 Code warning: Claude instance %s has a relative Binary path, so Groundwork cannot tell what it runs (%s).\n' "$id" "$where"
        continue
        ;;
      *)
        if [[ -z "$login_path" ]]; then
          printf 'T3 Code warning: Claude instance %s runs %s from PATH, but the login-shell PATH T3 Code reads could not be observed.\n' "$id" "$setting"
          continue
        fi
        if ! resolved="$(gw_cli_path_lookup "$setting" "$login_path")"; then
          printf 'T3 Code warning: Claude instance %s cannot resolve %s on the login-shell PATH T3 Code uses.\n' "$id" "$setting"
          printf 'Install Claude Code for the chosen owner, or set Binary path to %s (%s).\n' "$homebrew_claude" "$where"
          continue
        fi
        ;;
    esac
    real="$(gw_cli_resolve "$resolved" || true)"
    printf 'T3 Code: Claude instance %s would run %s%s.\n' "$id" "$resolved" "${real:+ (resolves to $real)}"
    if [[ "$owner" == homebrew && ! -e "$native" && ! -L "$native" ]] \
      && [[ "$real" == "$HOME/.local/share/claude/versions/"* ]]; then
      printf 'T3 Code warning: that is the native copy, after the handover to Homebrew. Clear Binary path or set it to %s (%s).\n' "$homebrew_claude" "$where"
    fi
  done <<<"$entries"
  return 0
}

# Report only: whether each T3 Code Claude instance caps Claude Code's
# subagents with Groundwork's values. The values and their reasons live in
# docs/claude.html#subagent-caps. T3's settings are never written, and
# nothing is added to a login shell, so a claude started from a terminal
# keeps the upstream defaults.
#
# What this relies on, from T3 Code's settings schema in its source (2026-11),
# not a documented format:
# - An instance's Environment variables are providerInstances.<id>.environment,
#   a list of {name, value, sensitive, valueRedacted?, secret?}. T3 Code
#   applies the list in order, so the last entry for a name wins.
# - A sensitive value is not in the file: it is stored as an empty value with
#   valueRedacted, or as a secret reference. It is reported as unconfirmable.
# - claudeAgent is a built-in instance, enabled by default, that runs even when
#   providerInstances has no entry for it. An instance is disabled when its
#   enabled or its config.enabled is false, unless a project override,
#   projectSettingsOverrides.<project>.providerInstances.<id>.enabled, is
#   true: it then still runs in that project, so it is checked as enabled.
# jq reads only the two names below and compares their values in place; no
# environment value is printed.
gw_t3_claude_subagent_caps_report() {
  local t3_home settings jq_bin rows id run first second state name want index fix
  local names=(CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH)
  local values=(4 1) states=() separator=$'\x1f'
  t3_home="${T3CODE_HOME:-}"
  [[ "$t3_home" == /* && "$t3_home" != *[[:cntrl:]]* ]] || t3_home="$HOME/.t3"
  if [[ ! -d "$t3_home" ]]; then
    echo "T3 Code: $t3_home not found; subagent caps not applicable."
    return 0
  fi
  settings="$t3_home/userdata/settings.json"
  # With no settings file, only the built-in instance runs, with no variables.
  rows="claudeAgent${separator}enabled${separator}missing${separator}missing"
  if [[ -e "$settings" ]]; then
    jq_bin="$(command -v jq || true)"
    if [[ -z "$jq_bin" ]]; then
      echo "T3 Code warning: jq is unavailable, so the Claude subagent caps in $settings were not read."
      return 0
    fi
    # One row per Claude instance, fields joined by the unit separator: its id
    # ("" when it is not safe to print), enabled or disabled, then for each
    # cap in order one of set, missing, different or sensitive.
    # shellcheck disable=SC2016 # $caps and $env are jq syntax, not shell expansions.
    if ! rows="$("$jq_bin" -r --arg sep "$separator" \
      --argjson caps "[[\"${names[0]}\",\"${values[0]}\"],[\"${names[1]}\",\"${values[1]}\"]]" '
        if type == "object" and ((.providerInstances // {}) | type) == "object" then
          (.providerInstances // {}) as $instances
          | ([(.projectSettingsOverrides // {}) | objects | .[]
              | objects | (.providerInstances // {}) | objects | to_entries[]
              | select((.value | type) == "object" and .value.enabled == true) | .key]) as $project_enabled
          | (if $instances | has("claudeAgent") then empty
             else ["claudeAgent", "enabled", "missing", "missing"] end),
            ($instances | to_entries[]
            | select((.value | type) == "object" and .value.driver == "claudeAgent")
            | (.value.environment // []) as $env
            | if ($env | type) == "array" then . else error("unrecognized") end
            | [(if .key | test("^[A-Za-z0-9_.-]+$") then .key else "" end),
               # config is optional. objects yields an empty stream when it is
               # missing, null, or not an object, and the if then drops the
               # enabled/disabled field so the cap states shift left.
               (if ((.value.enabled == false
                     or ((.value.config | type) == "object" and (.value.config.enabled == false)))
                    and (.key as $id | $project_enabled | index([$id]) | not))
                then "disabled" else "enabled" end)]
              + [$caps[] as [$name, $want]
                | ([$env[] | select(type == "object" and .name == $name)] | last) as $entry
                | if $entry == null then "missing"
                  elif $entry.secret != null or $entry.valueRedacted == true
                    or ($entry.sensitive == true and ($entry.value // "") == "") then "sensitive"
                  elif $entry.value == $want then "set"
                  else "different" end])
          | join($sep)
        else error("unrecognized") end' "$settings" 2>/dev/null)"; then
      echo "T3 Code warning: $settings is not in a format Groundwork recognizes, so the Claude subagent caps were not checked."
      echo "Check them in T3 Code → Settings → Providers → the Claude instance → Environment variables."
      return 0
    fi
  fi
  if [[ -z "$rows" ]]; then
    echo "T3 Code: no Claude provider instance in $settings; subagent caps not applicable."
    return 0
  fi
  while IFS="$separator" read -r id run first second; do
    if [[ ! "$id" =~ ^[A-Za-z0-9_.-]+$ ]]; then
      echo "T3 Code warning: a Claude instance in $settings has an id Groundwork cannot print safely; check its Environment variables in Settings → Providers."
      continue
    fi
    if [[ "$run" == disabled ]]; then
      printf 'T3 Code: Claude instance %s is disabled; subagent caps not checked.\n' "$id"
      continue
    fi
    states=("$first" "$second")
    fix=0
    for index in 0 1; do
      name="${names[index]}" want="${values[index]}" state="${states[index]}"
      case "$state" in
        set) printf 'T3 Code: Claude instance %s sets %s=%s.\n' "$id" "$name" "$want" ;;
        missing) printf 'T3 Code warning: Claude instance %s does not set %s (Groundwork value: %s).\n' "$id" "$name" "$want" ;;
        sensitive) printf 'T3 Code warning: Claude instance %s has %s stored as a sensitive value or secret, so Groundwork cannot confirm it is %s.\n' "$id" "$name" "$want" ;;
        *) printf 'T3 Code warning: Claude instance %s sets %s to a value other than %s.\n' "$id" "$name" "$want" ;;
      esac
      [[ "$state" == set ]] || fix=1
    done
    if [[ "$fix" -eq 1 ]]; then
      printf 'Fix it in T3 Code → Settings → Providers → %s → Environment variables: %s=%s and %s=%s.\n' \
        "$id" "${names[0]}" "${values[0]}" "${names[1]}" "${values[1]}"
    fi
  done <<<"$rows"
  return 0
}

# Report only: disk usage of T3 Code's Electron IndexedDB directory, measured
# via du without ever opening the database. No-op when the directory is absent.
# Warns above 512 MiB (overridable via GROUNDWORK_T3_INDEXEDDB_WARN_MIB) with
# safe object-store-only recovery instructions that preserve connection profiles.
gw_t3_indexeddb_report() {
  local os_name config_home dir warn_mib warn_kib kib size_human
  os_name="${GROUNDWORK_DOCTOR_OS:-$(uname -s 2>/dev/null || true)}"
  case "$os_name" in
    Darwin)
      dir="$HOME/Library/Application Support/t3code-v2/IndexedDB"
      ;;
    Linux)
      config_home="${XDG_CONFIG_HOME:-}"
      [[ "$config_home" == /* ]] || config_home="$HOME/.config"
      dir="$config_home/t3code-v2/IndexedDB"
      ;;
    *)
      return 0
      ;;
  esac
  [[ -d "$dir" ]] || return 0

  warn_mib="${GROUNDWORK_T3_INDEXEDDB_WARN_MIB:-512}"
  [[ "$warn_mib" =~ ^[0-9]+$ ]] || warn_mib=512
  warn_kib=$((warn_mib * 1024))

  if ! command -v du >/dev/null 2>&1 || ! command -v awk >/dev/null 2>&1; then
    printf 'T3 Code warning: IndexedDB directory (%s) size could not be measured (du or awk unavailable).\n' "$dir"
    return 0
  fi

  kib="$(du -skH "$dir" 2>/dev/null | awk 'NR == 1 { print $1 }')" || kib=""
  if [[ ! "$kib" =~ ^[0-9]+$ ]]; then
    printf 'T3 Code warning: IndexedDB directory (%s) size could not be measured.\n' "$dir"
    return 0
  fi

  size_human="$(awk -v kib="$kib" 'BEGIN {
    if (kib >= 1048576) printf "%.1f GiB\n", kib / 1048576
    else if (kib >= 1024) printf "%.1f MiB\n", kib / 1024
    else printf "%d KiB\n", kib
  }')"

  if ((kib > warn_kib)); then
    printf 'T3 Code warning: IndexedDB cache is %s (%s), above the %s MiB threshold.\n' \
      "$size_human" "$dir" "$warn_mib"
    echo 'Safe recovery (manual; groundwork-doctor never modifies T3 Code storage):'
    echo '  1. Confirm your threads are synced.'
    echo '  2. In T3 Code, open DevTools → Application → IndexedDB → t3code:connection-runtime.'
    echo '  3. Clear ONLY the "thread" object store.'
    echo '  NEVER delete the whole t3code:connection-runtime database: its "catalog" object store holds connection profiles, credentials, and remote tokens.'
  else
    printf 'T3 Code: IndexedDB cache is %s (%s; threshold %s MiB).\n' \
      "$size_human" "$dir" "$warn_mib"
  fi
  return 0
}

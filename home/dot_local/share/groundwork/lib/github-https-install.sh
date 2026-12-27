#!/usr/bin/env bash
# bash 3.2+ (stock macOS). Wire groundwork-core's owner-routed GitHub HTTPS
# credential helper and owner-routed gh CLI wrapper (core/git-credential/README.md)
# during setup/apply.
#
#   github-https-install.sh --core-dir PATH_TO_core_git-credential
#                           [--accounts-file PATH]
#                           [--gh-wrapper-dir PATH]
#
# Wrapper location:
#   Defaults to ${GROUNDWORK_GH_WRAPPER_DIR:-$HOME/.local/bin}, which Groundwork's
#   ~/.zshenv, ~/.zprofile, and ~/.zshrc keep ahead of Homebrew so ~/.local/bin/gh
#   wins on PATH for interactive shells, login shells, and non-interactive zsh -c
#   agent sessions. core's setup
#   installs it atomically, stays idempotent, refuses to overwrite a non-Groundwork
#   gh file or symlink, and always records the real gh binary in
#   github-https.gitconfig.
#
# Account map:
#   Default: jasondockery=jasondockery (the public personal owner).
#   Optional machine-local overrides/additions live in:
#     ${XDG_CONFIG_HOME:-$HOME/.config}/groundwork/github-https-accounts.conf
#   (override path with --accounts-file or GROUNDWORK_GITHUB_HTTPS_ACCOUNTS_FILE).
#   That file lists only settings that differ from or extend the default
#   (for example, a work Mac's work-org=work-account lines), one OWNER=ACCOUNT
#   pair per line, with optional # comments explaining each entry.
#
# Safety:
#   - Never writes SSH-to-HTTPS insteadOf / pushInsteadOf rewrites.
#   - Before calling core/git-credential/setup-github-https.sh, verifies every
#     mapped account has a token in gh (`gh auth token -h github.com -u <acct>`,
#     offline/local). Because owner-credential-helper.sh fails closed (quit=1)
#     for any mapped owner whose account has no token, activating the owned
#     file while a mapped account is logged out would break pushes for that
#     owner. When any mapped account is logged out, this script warns, writes
#     nothing, and exits 0 so existing pushes keep working and apply/update-all
#     never abort.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: github-https-install.sh --core-dir PATH [--accounts-file PATH] [--gh-wrapper-dir PATH]

Options:
  --core-dir PATH        path to the pinned core/git-credential directory
  --accounts-file PATH   optional local OWNER=ACCOUNT override file
                         (default: ${XDG_CONFIG_HOME:-$HOME/.config}/groundwork/github-https-accounts.conf)
  --gh-wrapper-dir PATH  directory to install the owner-routed gh wrapper into
                         (default: ${GROUNDWORK_GH_WRAPPER_DIR:-$HOME/.local/bin})
  -h, --help             show this help
EOF
}

core_dir=""
accounts_file="${GROUNDWORK_GITHUB_HTTPS_ACCOUNTS_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/groundwork/github-https-accounts.conf}"
wrapper_dir="${GROUNDWORK_GH_WRAPPER_DIR:-$HOME/.local/bin}"

while (($#)); do
  case "$1" in
    --core-dir)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        usage >&2
        exit 64
      fi
      core_dir="$2"
      shift 2
      ;;
    --accounts-file)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        usage >&2
        exit 64
      fi
      accounts_file="$2"
      shift 2
      ;;
    --gh-wrapper-dir)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        usage >&2
        exit 64
      fi
      wrapper_dir="$2"
      shift 2
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      exit 64
      ;;
  esac
done

if [[ -z "$core_dir" ]]; then
  usage >&2
  exit 64
fi

say() { printf 'Groundwork GitHub HTTPS credentials: %s\n' "$*"; }
warn() { printf 'Groundwork GitHub HTTPS credentials: WARNING: %s\n' "$*" >&2; }
lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
trim() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}
valid_owner_account() {
  local LC_ALL=C owner="$1" account="$2"
  case "$owner" in
    [a-z]*) ;;
    *) return 1 ;;
  esac
  case "$owner$account" in
    *[!A-Za-z0-9-]*) return 2 ;;
  esac
  if [[ -z "$account" || "${account#-}" != "$account" ]]; then
    return 3
  fi
  return 0
}

setup_script="$core_dir/setup-github-https.sh"
helper_script="$core_dir/owner-credential-helper.sh"

if [[ ! -f "$setup_script" || ! -f "$helper_script" ]]; then
  say "$core_dir is not in this checkout (is the core submodule checked out?); skipped."
  exit 0
fi

# Start with the default personal owner mapping. Local overrides add extra
# owners (such as a work Mac's org/account) or replace the default for an owner.
map_owners=("jasondockery")
map_accounts=("jasondockery")

set_mapping() {
  local owner="$1" account="$2" i
  for ((i = 0; i < ${#map_owners[@]}; i++)); do
    if [[ "${map_owners[i]}" == "$owner" ]]; then
      map_accounts[i]="$account"
      return 0
    fi
  done
  map_owners+=("$owner")
  map_accounts+=("$account")
}

if [[ -f "$accounts_file" ]]; then
  line_no=0
  while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
    line_no=$((line_no + 1))
    line="${raw_line%%#*}"
    line="$(trim "$line")"
    [[ -n "$line" ]] || continue
    case "$line" in
      *=*) ;;
      *)
        warn "$accounts_file:$line_no: expected OWNER=ACCOUNT; nothing was changed."
        exit 0
        ;;
    esac
    owner="$(lower "$(trim "${line%%=*}")")"
    account="$(trim "${line#*=}")"
    valid_rc=0
    valid_owner_account "$owner" "$account" || valid_rc=$?
    case "$valid_rc" in
      0) ;;
      1)
        warn "$accounts_file:$line_no: owner must start with a letter ($owner); nothing was changed."
        exit 0
        ;;
      2)
        warn "$accounts_file:$line_no: owner and account must use letters, digits, and hyphens; nothing was changed."
        exit 0
        ;;
      *)
        warn "$accounts_file:$line_no: invalid account name; nothing was changed."
        exit 0
        ;;
    esac
    set_mapping "$owner" "$account"
  done <"$accounts_file"
fi

gh_bin="$(bash "$helper_script" gh-path --after-dir "$wrapper_dir" 2>/dev/null || true)"
if [[ -z "$gh_bin" || ! -x "$gh_bin" ]]; then
  say "gh not found; skipped owner-routed GitHub HTTPS setup (existing git config left unchanged)."
  exit 0
fi

# Verify every mapped account has a token in gh before invoking core's setup.
# Tokens are checked only for non-emptiness and are never printed or logged.
checked_accounts=" "
missing_accounts=()
for account in "${map_accounts[@]}"; do
  case "$checked_accounts" in
    *" $account "*) continue ;;
  esac
  checked_accounts="${checked_accounts}${account} "
  token="$(GH_PROMPT_DISABLED=1 "$gh_bin" auth token -h github.com -u "$account" </dev/null 2>/dev/null || true)"
  case "$token" in
    '' | *[[:space:]]*)
      missing_accounts+=("$account")
      ;;
  esac
  token=""
done

if [[ ${#missing_accounts[@]} -gt 0 ]]; then
  owned_file="${XDG_CONFIG_HOME:-$HOME/.config}/groundwork/github-https.gitconfig"
  missing_list=""
  for account in "${missing_accounts[@]}"; do
    if [[ -n "$missing_list" ]]; then
      missing_list="${missing_list}, ${account}"
    else
      missing_list="$account"
    fi
  done
  warn "mapped gh account(s) not logged in: ${missing_list}."
  if [[ -f "$owned_file" ]]; then
    warn "$owned_file already exists and was left unchanged; owners already mapped to a logged-out account will fail closed until you sign back in (or remove $owned_file to fall back to gh's active account)."
  else
    warn "skipped owner-routed GitHub HTTPS setup so existing git pushes and fetches keep working."
  fi
  warn "sign in with 'gh auth login --hostname github.com --git-protocol https', then rerun 'chezmoi apply'."
  exit 0
fi

setup_args=("--install-gh-wrapper" "$wrapper_dir")
for ((i = 0; i < ${#map_owners[@]}; i++)); do
  setup_args+=("--map" "${map_owners[i]}=${map_accounts[i]}")
done

setup_out=""
setup_rc=0
setup_out="$(bash "$setup_script" "${setup_args[@]}" 2>&1)" || setup_rc=$?

if [[ "$setup_rc" -ne 0 ]]; then
  warn "core setup-github-https.sh exited $setup_rc; apply continues without aborting:"
  printf '%s\n' "$setup_out" | sed 's/^/  /' >&2
  warn "run 'groundwork-doctor --github-https' to diagnose."
  exit 0
fi

if [[ "$setup_out" != "setup-github-https: nothing changed" && -n "$setup_out" ]]; then
  printf '%s\n' "$setup_out"
fi

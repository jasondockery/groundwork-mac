#!/usr/bin/env python3
"""Sealed unit and fixture tests for macOS Developer & AI Exclusion Check (#207).

Every test runs against an isolated temporary HOME, fake app directories,
fake TCC.db / VolumeConfiguration.plist, and PATH shims for tmutil and defaults.
No real host home, Time Machine state, TCC database, or defaults domain is
read or modified. Deterministic on both Linux and macOS.
"""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HELPER = REPO / "home/dot_local/bin/executable_groundwork-dev-exclusions"
HOOK = REPO / "home/run_after_35-dev-ai-exclusions.sh.tmpl"
DOCTOR = REPO / "home/dot_local/bin/executable_groundwork-doctor"
RUNNER = REPO / "home/dot_local/bin/executable_groundwork-update-run.tmpl"

TMUTIL_STUB = """#!/bin/bash
set -eu
printf 'tmutil %s\\n' "$*" >>"$CMD_LOG"
sub="${1:-}"
shift || true
case "$sub" in
  isexcluded)
    target="$1"
    if [[ -f "$TM_STATE" ]] && grep -qxF "$target" "$TM_STATE"; then
      printf '[Excluded]  %s\\n' "$target"
    else
      printf '[Included]  %s\\n' "$target"
    fi
    exit 0
    ;;
  addexclusion)
    if [[ "${1:-}" == "-p" ]]; then
      echo "FORBIDDEN_ADMIN_FLAG -p" >>"$CMD_LOG"
      exit 99
    fi
    target="$1"
    if [[ "${TM_ADD_FAIL:-0}" == "1" ]]; then
      echo "tmutil: injected failure" >&2
      exit 1
    fi
    printf '%s\\n' "$target" >>"$TM_STATE"
    exit 0
    ;;
  removeexclusion)
    echo "FORBIDDEN_REMOVE $*" >>"$CMD_LOG"
    exit 98
    ;;
  *)
    echo "UNEXPECTED_TMUTIL $sub $*" >>"$CMD_LOG"
    exit 97
    ;;
esac
"""

DEFAULTS_STUB = """#!/bin/bash
set -eu
printf 'defaults %s\\n' "$*" >>"$CMD_LOG"
if [[ "${1:-}" != "read" ]]; then
  echo "FORBIDDEN_DEFAULTS_WRITE $*" >>"$CMD_LOG"
  exit 96
fi
domain="${2:-}"
key="${3:-}"
python3 -B - "$DEFAULTS_JSON" "$domain" "$key" <<'PY'
import json, sys
path, domain, key = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    with open(path, 'r', encoding='utf-8') as fh:
        store = json.load(fh)
except OSError:
    sys.exit(1)
if domain not in store:
    sys.exit(1)
val = store[domain]
if key:
    if not isinstance(val, dict) or key not in val:
        sys.exit(1)
    val = val[key]
if isinstance(val, list):
    print("(")
    for i, item in enumerate(val):
        comma = "," if i < len(val) - 1 else ""
        print(f'    "{item}"{comma}')
    print(")")
elif isinstance(val, dict):
    print("{")
    for k, v in val.items():
        print(f"    {k} = {v};")
    print("}")
else:
    print(val)
PY
"""

SUDO_FORBIDDEN_STUB = """#!/bin/bash
printf 'FORBIDDEN_SUDO %s\\n' "$*" >>"$CMD_LOG"
echo "sudo must never be called" >&2
exit 95
"""

MDLS_STUB = """#!/bin/bash
set -eu
printf 'mdls %s\\n' "$*" >>"$CMD_LOG"
target="${!#}"
python3 -B - "$SPOTLIGHT_META_JSON" "$target" <<'PY'
import json, sys
path, target = sys.argv[1], sys.argv[2]
try:
    with open(path, 'r', encoding='utf-8') as fh:
        store = json.load(fh)
except OSError:
    sys.exit(1)
mdls_map = store.get("mdls", {})
if target not in mdls_map:
    print("(null)")
    sys.exit(0)
print(mdls_map[target])
PY
"""

MDFIND_STUB = """#!/bin/bash
set -eu
printf 'mdfind %s\\n' "$*" >>"$CMD_LOG"
onlyin=""
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "-onlyin" && $# -ge 2 ]]; then
    onlyin="$2"
    shift 2
    continue
  fi
  shift
done
python3 -B - "$SPOTLIGHT_META_JSON" "$onlyin" <<'PY'
import json, sys
path, target = sys.argv[1], sys.argv[2]
try:
    with open(path, 'r', encoding='utf-8') as fh:
        store = json.load(fh)
except OSError:
    sys.exit(1)
counts = store.get("mdfind", {})
if target not in counts:
    sys.exit(1)
print(counts[target])
PY
"""


def _write_plist_bundle(app_dir: Path, bundle_id: str, *, binary: bool = False) -> Path:
    contents = app_dir / "Contents"
    contents.mkdir(parents=True, exist_ok=True)
    fmt = plistlib.FMT_BINARY if binary else plistlib.FMT_XML
    (contents / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": bundle_id}, fmt=fmt)
    )
    return app_dir


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class DevExclusionsFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="gw-dev-excl-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.state = self.root / "state"
        self.config = self.root / "config"
        self.sys_apps = self.root / "Applications"
        self.user_apps = self.home / "Applications"
        self.util_apps = self.root / "SystemUtilities"
        for d in (self.state, self.config, self.sys_apps, self.user_apps, self.util_apps):
            d.mkdir(parents=True)

        self.shims = self.root / "shims"
        self.shims.mkdir()
        self.cmd_log = self.root / "commands.log"
        self.tm_state = self.root / "tm-excluded.txt"
        self.defaults_json = self.root / "defaults.json"
        self.spotlight_meta_json = self.root / "spotlight-meta.json"
        self.spotlight_plist = self.root / "VolumeConfiguration.plist"
        self.tcc_db = self.root / "TCC.db"

        self._install_shim("tmutil", TMUTIL_STUB)
        self._install_shim("defaults", DEFAULTS_STUB)
        self._install_shim("sudo", SUDO_FORBIDDEN_STUB)
        self._install_shim("mdls", MDLS_STUB)
        self._install_shim("mdfind", MDFIND_STUB)
        self._set_defaults({"com.apple.assistant.support": {"Assistant Enabled": 0}})
        self._set_spotlight_meta({})

        self.bash = "/bin/bash" if Path("/bin/bash").is_file() else shutil.which("bash")
        self.assertIsNotNone(self.bash)

    def _install_shim(self, name: str, script: str) -> Path:
        path = self.shims / name
        path.write_text(textwrap.dedent(script).lstrip("\n"), encoding="utf-8")
        path.chmod(0o755)
        return path

    def _set_defaults(self, data: dict) -> None:
        self.defaults_json.write_text(json.dumps(data), encoding="utf-8")

    def _set_spotlight_meta(self, data: dict) -> None:
        self.spotlight_meta_json.write_text(json.dumps(data), encoding="utf-8")

    def _write_spotlight_plist(self, exclusions: list[str], *, binary: bool = True) -> None:
        fmt = plistlib.FMT_BINARY if binary else plistlib.FMT_XML
        self.spotlight_plist.write_bytes(
            plistlib.dumps({"Exclusions": exclusions, "Version": 4}, fmt=fmt)
        )

    def _write_tcc_db(self, rows: list[tuple[str, str, int]], *, legacy_schema: bool = False) -> None:
        if self.tcc_db.exists():
            self.tcc_db.unlink()
        conn = sqlite3.connect(str(self.tcc_db))
        try:
            if legacy_schema:
                conn.execute(
                    "CREATE TABLE access (service TEXT, client TEXT, allowed INTEGER)"
                )
                conn.executemany("INSERT INTO access VALUES (?, ?, ?)", rows)
            else:
                conn.execute(
                    "CREATE TABLE access (service TEXT, client TEXT, auth_value INTEGER)"
                )
                conn.executemany("INSERT INTO access VALUES (?, ?, ?)", rows)
            conn.commit()
        finally:
            conn.close()

    def _env(self, *, os_name: str = "Darwin", extra: dict[str, str] | None = None) -> dict[str, str]:
        base_path = "/usr/bin:/bin"
        if Path("/opt/homebrew/bin").is_dir():
            base_path = f"{base_path}:/opt/homebrew/bin"
        env = {
            "HOME": str(self.home),
            "XDG_STATE_HOME": str(self.state),
            "XDG_CONFIG_HOME": str(self.config),
            "PATH": f"{self.shims}:{base_path}",
            "CMD_LOG": str(self.cmd_log),
            "TM_STATE": str(self.tm_state),
            "DEFAULTS_JSON": str(self.defaults_json),
            "SPOTLIGHT_META_JSON": str(self.spotlight_meta_json),
            "GROUNDWORK_DEV_EXCLUSIONS_OS": os_name,
            "GROUNDWORK_DEV_EXCLUSIONS_APP_DIRS": f"{self.sys_apps}:{self.user_apps}:{self.util_apps}",
            "GROUNDWORK_DEV_EXCLUSIONS_TCC_DB": str(self.tcc_db),
            "GROUNDWORK_SPOTLIGHT_PLIST": str(self.spotlight_plist),
            "GROUNDWORK_CODE_DIR": str(self.home / "code"),
            "LC_ALL": "C",
        }
        if extra:
            env.update(extra)
        return env

    def _run(self, *args: str, os_name: str = "Darwin", extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        res = subprocess.run(
            [self.bash, str(HELPER), *args],
            env=self._env(os_name=os_name, extra=extra),
            text=True,
            capture_output=True,
            check=False,
        )
        log = self.cmd_log.read_text(encoding="utf-8") if self.cmd_log.exists() else ""
        self.assertNotIn("FORBIDDEN_SUDO", log, f"sudo was invoked!\n{log}")
        self.assertNotIn("FORBIDDEN_ADMIN_FLAG", log, f"tmutil -p was invoked!\n{log}")
        self.assertNotIn("FORBIDDEN_REMOVE", log, f"tmutil removeexclusion was invoked!\n{log}")
        self.assertNotIn("FORBIDDEN_DEFAULTS_WRITE", log, f"defaults write was invoked!\n{log}")
        return res

    def _log_lines(self) -> list[str]:
        if not self.cmd_log.exists():
            return []
        return self.cmd_log.read_text(encoding="utf-8").splitlines()

    def _clear_log(self) -> None:
        if self.cmd_log.exists():
            self.cmd_log.unlink()

    # --- 1. Hostile CLI & safe-mutating-cli tests ---

    def test_help_and_invalid_args_do_zero_work(self) -> None:
        help_res = self._run("--help")
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("groundwork-dev-exclusions", help_res.stdout)
        self.assertEqual(self._log_lines(), [])

        for bad in (
            ("--bogus",),
            ("bogus",),
            ("status", "--quiet"),
            ("status", "extra"),
            ("check", "--yes"),
            ("check", "--no-advisories"),
            ("apply", "--yes"),
            ("apply", "extra"),
            ("ack",),
            ("ack", "unknown"),
            ("ack", "devtools"),
            ("ack", "devtools", "--all", "Ghostty"),
            ("ack", "--all", "extra"),
            ("reset-ack", "--bogus"),
            ("reset-ack", "extra"),
        ):
            with self.subTest(bad=bad):
                res = self._run(*bad)
                self.assertEqual(res.returncode, 64, f"expected 64 for {bad}: {res.stdout}{res.stderr}")
                self.assertEqual(self._log_lines(), [])

    def test_ack_validates_all_targets_before_mutating(self) -> None:
        res = self._run("ack", "devtools", "com.mitchellh.ghostty", "not-a-valid-app")
        self.assertEqual(res.returncode, 64)
        ack_path = self.state / "groundwork/dev-exclusions-ack.tsv"
        self.assertFalse(ack_path.exists(), "partial ack written despite invalid target")

    # --- 2. Non-macOS no-op & Omarchy refusal ---

    def test_non_macos_is_noop(self) -> None:
        (self.home / ".t3").mkdir()
        (self.home / "worktrees").mkdir()
        for args in (("apply", "--quiet"), ("check", "--quiet")):
            res = self._run(*args, os_name="Linux")
            self.assertEqual(res.returncode, 0)
            self.assertEqual(res.stdout, "")
            self.assertEqual(res.stderr, "")
        res_status = self._run("status", os_name="Linux")
        self.assertEqual(res_status.returncode, 0)
        self.assertIn("only on macOS", res_status.stdout)
        self.assertEqual(self._log_lines(), [])
        self.assertFalse((self.home / ".t3/.metadata_never_index").exists())
        self.assertFalse((self.home / "worktrees/.metadata_never_index").exists())

    def test_omarchy_fails_closed(self) -> None:
        self._install_shim("omarchy", "#!/bin/bash\nexit 0\n")
        res = self._run("apply")
        self.assertEqual(res.returncode, 1)
        self.assertIn("Omarchy", res.stderr)
        self.assertEqual(self._log_lines(), [])

    # --- 3. Time Machine + .metadata_never_index ---

    def test_missing_and_optional_dirs_are_never_created(self) -> None:
        res = self._run("apply", "--quiet")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout, "")
        self.assertEqual(self._log_lines(), ["defaults read com.apple.assistant.support Assistant Enabled", "defaults read com.apple.CloudSubscriptionFeatures.optIn"])
        for name in (".t3", "worktrees", ".sworps-worktrees", ".pnpm-store", ".colima", ".orbstack"):
            self.assertFalse((self.home / name).exists())

    def test_timemachine_and_markers_idempotent_and_preserve_user_files(self) -> None:
        t3 = self.home / ".t3"
        t3_wt = t3 / "worktrees"
        wt = self.home / "worktrees"
        sworps = self.home / ".sworps-worktrees"
        pnpm_store = self.home / ".pnpm-store"
        colima = self.home / ".colima"
        # Deliberately omit ~/.orbstack to prove absent optional dirs are skipped.
        for d in (t3, t3_wt, wt, sworps, pnpm_store, colima):
            d.mkdir(parents=True)

        # Put sentinel user files inside, including ~/.sworps-worktrees and an existing marker.
        sworps_user = sworps / "important.txt"
        sworps_user.write_text("do not touch\n", encoding="utf-8")
        t3_user = t3 / "state.json"
        t3_user.write_text('{"ok":true}\n', encoding="utf-8")
        existing_marker = pnpm_store / ".metadata_never_index"
        existing_marker.write_text("keep-existing-content\n", encoding="utf-8")
        # Pre-exclude ~/.colima to verify already-excluded dirs do not call addexclusion.
        self.tm_state.write_text(f"{colima}\n", encoding="utf-8")
        # Exclude ~/worktrees from Spotlight so Spotlight advisory stays quiet.
        self._write_spotlight_plist([str(wt)])

        # Read-only check must NOT mutate anything.
        chk = self._run("check", "--quiet")
        self.assertEqual(chk.returncode, 0)
        self.assertIn("not excluded", chk.stdout)
        self.assertIn("missing marker", chk.stdout)
        self.assertFalse((t3 / ".metadata_never_index").exists())
        self.assertNotIn("tmutil addexclusion", "\n".join(self._log_lines()))
        self._clear_log()

        # First apply adds exclusions (without -p) and creates missing markers.
        res = self._run("apply", "--quiet")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("excluded from Time Machine", res.stdout)
        self.assertIn("created .metadata_never_index", res.stdout)

        log = self._log_lines()
        for d in (t3, wt, sworps, pnpm_store):
            self.assertIn(f"tmutil addexclusion {d}", log)
        # ~/.colima was already excluded, so addexclusion must not be called for it.
        self.assertNotIn(f"tmutil addexclusion {colima}", log)
        # ~/.orbstack does not exist, so tmutil must not touch it.
        self.assertNotIn(f"tmutil isexcluded {self.home / '.orbstack'}", log)
        self.assertFalse((self.home / ".orbstack").exists())

        # Markers exist for all present dirs + ~/.t3/worktrees.
        for d in (t3, t3_wt, wt, sworps, pnpm_store, colima):
            self.assertTrue((d / ".metadata_never_index").is_file(), f"missing marker in {d}")
        # Existing marker and user files are completely untouched.
        self.assertEqual(existing_marker.read_text(encoding="utf-8"), "keep-existing-content\n")
        self.assertEqual(sworps_user.read_text(encoding="utf-8"), "do not touch\n")
        self.assertEqual(t3_user.read_text(encoding="utf-8"), '{"ok":true}\n')
        self.assertEqual(sorted(p.name for p in sworps.iterdir()), [".metadata_never_index", "important.txt"])

        # Second apply --quiet must be 100% QUIET and invoke ZERO addexclusion calls!
        self._clear_log()
        res2 = self._run("apply", "--quiet")
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertEqual(res2.stdout, "")
        self.assertEqual(res2.stderr, "")
        self.assertNotIn("tmutil addexclusion", "\n".join(self._log_lines()))

        # check --quiet is also 100% QUIET now.
        chk2 = self._run("check", "--quiet")
        self.assertEqual(chk2.returncode, 0)
        self.assertEqual(chk2.stdout, "")
        self.assertEqual(chk2.stderr, "")

    def test_symlink_marker_is_not_overwritten(self) -> None:
        t3 = self.home / ".t3"
        t3.mkdir()
        victim = self.root / "victim.txt"
        victim.write_text("safe\n", encoding="utf-8")
        (t3 / ".metadata_never_index").symlink_to(victim)
        self.tm_state.write_text(f"{t3}\n", encoding="utf-8")

        res = self._run("apply", "--quiet")
        self.assertEqual(res.returncode, 0)
        self.assertIn("skipped non-regular path", res.stdout)
        self.assertEqual(victim.read_text(encoding="utf-8"), "safe\n")

    # --- 4. iCloud Desktop / Documents bounded git check ---

    def test_icloud_silent_when_not_synced(self) -> None:
        repo = self.home / "Desktop/my-repo/.git"
        repo.mkdir(parents=True)
        res = self._run("check", "--quiet")
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "")

    def test_icloud_warns_for_repo_and_worktree_and_is_bounded(self) -> None:
        desktop = self.home / "Desktop"
        documents = self.home / "Documents"
        desktop.mkdir()
        documents.mkdir()
        cloud_root = self.home / "Library/Mobile Documents/com~apple~CloudDocs"
        cloud_root.mkdir(parents=True)
        # Modern macOS layout: CloudDocs/Desktop -> ~/Desktop
        (cloud_root / "Desktop").symlink_to(desktop)
        # Documents not synced here -> repo in Documents must NOT warn.
        (documents / "local-repo/.git").mkdir(parents=True)

        # Clean synced Desktop stays quiet.
        res_clean = self._run("check", "--quiet")
        self.assertEqual(res_clean.returncode, 0)
        self.assertEqual(res_clean.stdout, "")

        # Repo nested too deep (> maxdepth 3) is NOT crawled -> stays quiet.
        (desktop / "a/b/c/too-deep/.git").mkdir(parents=True)
        res_deep = self._run("check", "--quiet")
        self.assertEqual(res_deep.returncode, 0)
        self.assertEqual(res_deep.stdout, "")

        # Repo (.git dir) at depth 2 and worktree (.git file) at depth 2 warn.
        (desktop / "proj/.git").mkdir(parents=True)
        wt_dir = desktop / "wt"
        wt_dir.mkdir()
        (wt_dir / ".git").write_text("gitdir: /somewhere\n", encoding="utf-8")

        res_dirty = self._run("check", "--quiet")
        self.assertEqual(res_dirty.returncode, 0)
        self.assertIn("iCloud Desktop/Documents git warning", res_dirty.stdout)
        self.assertIn("~/Desktop/proj", res_dirty.stdout)
        self.assertIn("~/Desktop/wt", res_dirty.stdout)
        self.assertNotIn("~/Documents/local-repo", res_dirty.stdout)
        self.assertNotIn("too-deep", res_dirty.stdout)

    def test_icloud_classic_symlink_and_cap(self) -> None:
        cloud_docs = self.home / "Library/Mobile Documents/com~apple~CloudDocs/Documents"
        cloud_docs.mkdir(parents=True)
        (self.home / "Documents").symlink_to(cloud_docs)
        for idx in range(15):
            (cloud_docs / f"repo-{idx:02d}/.git").mkdir(parents=True)

        res = self._run("check", "--quiet")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("iCloud Desktop/Documents git warning", res.stdout)
        # Bounded to at most 10 reported repos per folder.
        found_lines = [line for line in res.stdout.splitlines() if "~/Documents/repo-" in line]
        self.assertEqual(len(found_lines), 10)

    # --- 5. Spotlight Search Privacy advisory ---

    def test_spotlight_advisory_live_plist_and_dot_folders(self) -> None:
        code = self.home / "code"
        wt = self.home / "worktrees"
        t3 = self.home / ".t3"
        code.mkdir()
        wt.mkdir()
        t3.mkdir()
        (t3 / ".metadata_never_index").touch()
        (wt / ".metadata_never_index").touch()
        self.tm_state.write_text(f"{t3}\n{wt}\n", encoding="utf-8")

        # Live plist excludes ~/code via /System/Volumes/Data (case-variant), misses ~/worktrees.
        self._write_spotlight_plist([f"/System/Volumes/Data{str(code).upper()}/"])
        res = self._run("check", "--quiet")
        self.assertEqual(res.returncode, 0)
        self.assertIn("Spotlight Search Privacy advisory", res.stdout)
        self.assertIn("~/worktrees", res.stdout)
        self.assertIn(f"open -R {wt}", res.stdout)
        self.assertIn('open "x-apple.systempreferences:com.apple.Spotlight-Settings.extension"', res.stdout)
        self.assertIn("groundwork-dev-exclusions ack spotlight --all", res.stdout)
        self.assertNotIn("~/code", res.stdout)
        # Dot-folder ~/.t3 is NEVER nagged for Spotlight Search Privacy (#145).
        self.assertNotIn("~/.t3", res.stdout)

        # Acknowledging ~/worktrees silences it even when live plist is readable.
        self.assertEqual(self._run("ack", "spotlight", "--all").returncode, 0)
        self.assertEqual(self._run("check", "--quiet").stdout, "")
        self.assertEqual(self._run("reset-ack", "--yes").returncode, 0)
        self.assertIn("~/worktrees", self._run("check", "--quiet").stdout)

        # Adding ~/worktrees to live plist makes it completely quiet.
        self._write_spotlight_plist([str(code), str(wt)], binary=False)
        res_clean = self._run("check", "--quiet")
        self.assertEqual(res_clean.returncode, 0)
        self.assertEqual(res_clean.stdout, "")

    def test_spotlight_advisory_live_metadata_when_plist_unreadable(self) -> None:
        code = self.home / "code"
        wt = self.home / "worktrees"
        code.mkdir()
        wt.mkdir()
        (wt / ".metadata_never_index").touch()
        self.tm_state.write_text(f"{wt}\n", encoding="utf-8")

        # Plist absent (unreadable without sudo).
        # 1) ~/worktrees is excluded live (mdls=(null) while $HOME is indexed, mdfind=0)
        #    and is NOT in spotlight-exclusions.tsv -> must stay quiet!
        # 2) ~/code IS in spotlight-exclusions.tsv (stale record), but live mdls/mdfind
        #    prove it is indexed -> stale record must NOT hide live evidence!
        gw_state = self.state / "groundwork"
        gw_state.mkdir(parents=True)
        (gw_state / "spotlight-exclusions.tsv").write_text(f"groundwork\t{code}\n", encoding="utf-8")
        self._set_spotlight_meta({
            "mdls": {
                str(self.home): "2024-04-12 14:13:25 +0000",
                str(wt): "(null)",
                str(code): "2026-12-27 01:00:00 +0000",
            },
            "mdfind": {
                str(wt): 0,
                str(code): 42,
            },
        })

        res = self._run("check", "--quiet")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("~/code", res.stdout)
        self.assertNotIn("~/worktrees", res.stdout)

        # Once ~/code is also excluded live, check --quiet is completely silent.
        self._set_spotlight_meta({
            "mdls": {
                str(self.home): "2024-04-12 14:13:25 +0000",
                str(wt): "(null)",
                str(code): "(null)",
            },
            "mdfind": {
                str(wt): 0,
                str(code): 0,
            },
        })
        self.assertEqual(self._run("check", "--quiet").stdout, "")

    def test_spotlight_advisory_uses_groundwork_spotlight_record_and_ack_and_opt_out(self) -> None:
        code = self.home / "code"
        wt = self.home / "worktrees"
        code.mkdir()
        wt.mkdir()
        (wt / ".metadata_never_index").touch()
        self.tm_state.write_text(f"{wt}\n", encoding="utf-8")
        # Plist absent (simulates unreadable without sudo/FDA).
        gw_state = self.state / "groundwork"
        gw_state.mkdir(parents=True)
        # groundwork-spotlight already recorded ~/code.
        (gw_state / "spotlight-exclusions.tsv").write_text(f"groundwork\t{code}\n", encoding="utf-8")

        res = self._run("check", "--quiet")
        self.assertEqual(res.returncode, 0)
        self.assertIn("~/worktrees", res.stdout)
        self.assertNotIn("~/code", res.stdout)
        self.assertIn("groundwork-dev-exclusions ack spotlight --all", res.stdout)

        # Acknowledge ~/worktrees -> quiet!
        ack_res = self._run("ack", "spotlight", "--all")
        self.assertEqual(ack_res.returncode, 0)
        self.assertEqual(self._run("check", "--quiet").stdout, "")

        # Reset preview does NOT clear ack.
        prev = self._run("reset-ack")
        self.assertEqual(prev.returncode, 0)
        self.assertIn("Preview:", prev.stdout)
        self.assertEqual(self._run("check", "--quiet").stdout, "")

        # Reset --yes clears ack -> ~/worktrees flagged again.
        cleared = self._run("reset-ack", "--yes")
        self.assertEqual(cleared.returncode, 0)
        self.assertIn("~/worktrees", self._run("check", "--quiet").stdout)

        # groundwork-spotlight opt-out silences Spotlight advisory.
        (gw_state / "spotlight-exclusions-off").write_text("off\n", encoding="utf-8")
        self.assertEqual(self._run("check", "--quiet").stdout, "")

    # --- 6. Privacy & Security > Developer Tools advisory ---

    def test_devtools_readable_tcc_db_never_modified(self) -> None:
        _write_plist_bundle(self.sys_apps / "Ghostty.app", "com.mitchellh.ghostty")
        _write_plist_bundle(self.sys_apps / "T3 Code (Nightly).app", "com.t3tools.t3code", binary=True)
        _write_plist_bundle(self.user_apps / "Cursor.app", "com.todesktop.230313mzl4w4u92")

        self._write_tcc_db([
            ("kTCCServiceDeveloperTool", "com.mitchellh.ghostty", 2),
            ("kTCCServiceDeveloperTool", "com.t3tools.t3code", 0),
        ])
        before_hash = _sha256(self.tcc_db)

        res = self._run("check", "--quiet")
        self.assertEqual(res.returncode, 0)
        self.assertEqual(_sha256(self.tcc_db), before_hash, "TCC.db must never be modified")
        self.assertIn("Privacy & Security > Developer Tools advisory", res.stdout)
        self.assertIn("T3 Code (com.t3tools.t3code)", res.stdout)
        self.assertIn("Cursor (com.todesktop.230313mzl4w4u92)", res.stdout)
        self.assertNotIn("Ghostty", res.stdout)
        self.assertIn('open "x-apple.systempreferences:com.apple.preference.security?Privacy_DevTools"', res.stdout)

        # Granting the remaining two in TCC makes it completely quiet without ack.
        self._write_tcc_db([
            ("kTCCServiceDeveloperTool", "com.mitchellh.ghostty", 2),
            ("kTCCServiceDeveloperTool", "com.t3tools.t3code", 2),
            ("kTCCServiceDeveloperTool", "com.todesktop.230313mzl4w4u92", 2),
        ])
        self.assertEqual(self._run("check", "--quiet").stdout, "")

    def test_devtools_wal_mode_tcc_db_in_readonly_dir_without_shm(self) -> None:
        _write_plist_bundle(self.sys_apps / "Ghostty.app", "com.mitchellh.ghostty")
        _write_plist_bundle(self.sys_apps / "Cursor.app", "com.todesktop.230313mzl4w4u92")

        # Directory with spaces + WAL-mode TCC.db + chmod 0555 + no -shm file.
        ro_dir = self.root / "TCC Support Dir"
        ro_dir.mkdir()
        wal_db = ro_dir / "TCC.db"
        conn = sqlite3.connect(str(wal_db))
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("CREATE TABLE access (service TEXT, client TEXT, auth_value INTEGER)")
            conn.execute(
                "INSERT INTO access VALUES (?, ?, ?)",
                ("kTCCServiceDeveloperTool", "com.mitchellh.ghostty", 2),
            )
            conn.commit()
        finally:
            conn.close()
        for sidecar in (ro_dir / "TCC.db-shm", ro_dir / "TCC.db-wal"):
            if sidecar.exists():
                sidecar.unlink()
        ro_dir.chmod(0o555)
        self.addCleanup(lambda: ro_dir.chmod(0o755))

        res = self._run("check", "--quiet", extra={"GROUNDWORK_DEV_EXCLUSIONS_TCC_DB": str(wal_db)})
        self.assertEqual(res.returncode, 0, res.stderr)
        # Ghostty is granted in WAL TCC.db via immutable=1 URI fallback; Cursor is flagged.
        self.assertNotIn("Ghostty (com.mitchellh.ghostty)", res.stdout)
        self.assertIn("Cursor (com.todesktop.230313mzl4w4u92)", res.stdout)
        self.assertNotIn("TCC.db is not readable", res.stdout)
        self.assertFalse((ro_dir / "TCC.db-shm").exists())

    def test_devtools_unreadable_tcc_and_newly_installed_app_ack_flow(self) -> None:
        _write_plist_bundle(self.sys_apps / "Ghostty.app", "com.mitchellh.ghostty")
        _write_plist_bundle(self.util_apps / "Terminal.app", "com.apple.Terminal")
        # TCC.db absent (unreadable without FDA).
        res = self._run("check", "--quiet")
        self.assertEqual(res.returncode, 0)
        self.assertIn("TCC.db is not readable", res.stdout)
        self.assertIn("Ghostty (com.mitchellh.ghostty)", res.stdout)
        self.assertIn("Terminal (com.apple.Terminal)", res.stdout)

        # Acknowledge by name + --all
        self.assertEqual(self._run("ack", "devtools", "Ghostty").returncode, 0)
        res_partial = self._run("check", "--quiet")
        self.assertNotIn("Ghostty", res_partial.stdout)
        self.assertIn("Terminal (com.apple.Terminal)", res_partial.stdout)

        self.assertEqual(self._run("ack", "devtools", "--all").returncode, 0)
        self.assertEqual(self._run("check", "--quiet").stdout, "")

        # Installing a NEW dev app surfaces ONLY that new app!
        _write_plist_bundle(self.sys_apps / "Zed.app", "dev.zed.Zed")
        res_new = self._run("check", "--quiet")
        self.assertIn("Zed (dev.zed.Zed)", res_new.stdout)
        self.assertNotIn("Ghostty", res_new.stdout)
        self.assertNotIn("Terminal", res_new.stdout)

    # --- 7. Apple Intelligence & Siri advisory ---

    def test_siri_quiet_when_both_siri_and_apple_intelligence_off(self) -> None:
        _write_plist_bundle(self.sys_apps / "Ghostty.app", "com.mitchellh.ghostty")
        _write_plist_bundle(self.sys_apps / "Obsidian.app", "md.obsidian")
        self._set_defaults({
            "com.apple.assistant.support": {"Assistant Enabled": 0},
            "com.apple.CloudSubscriptionFeatures.optIn": {"154654933": 0},
            "com.apple.suggestions": {"AppCanShowSiriSuggestionsBlacklist": []},
        })
        self._write_tcc_db([("kTCCServiceDeveloperTool", "com.mitchellh.ghostty", 2)])

        res = self._run("check", "--quiet")
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "")

    def test_siri_flags_unmuted_and_quiets_when_muted(self) -> None:
        _write_plist_bundle(self.sys_apps / "Ghostty.app", "com.mitchellh.ghostty")
        _write_plist_bundle(self.sys_apps / "T3 Code (Nightly).app", "com.t3tools.t3code")
        _write_plist_bundle(self.sys_apps / "Antigravity.app", "com.google.antigravity")
        _write_plist_bundle(self.sys_apps / "Obsidian.app", "md.obsidian")
        self._write_tcc_db([
            ("kTCCServiceDeveloperTool", "com.mitchellh.ghostty", 2),
            ("kTCCServiceDeveloperTool", "com.t3tools.t3code", 2),
            ("kTCCServiceDeveloperTool", "com.google.antigravity", 2),
        ])

        # Siri off, Apple Intelligence ON -> must still check com.apple.suggestions!
        self._set_defaults({
            "com.apple.assistant.support": {"Assistant Enabled": 0},
            "com.apple.CloudSubscriptionFeatures.optIn": {"154654933": 1},
            "com.apple.suggestions": {
                "SiriCanLearnFromAppBlacklist": ["com.mitchellh.ghostty"],
                "AppCanShowSiriSuggestionsBlacklist": ["md.obsidian"],
            },
        })
        res = self._run("check", "--quiet")
        self.assertEqual(res.returncode, 0)
        self.assertIn("Apple Intelligence & Siri advisory", res.stdout)
        self.assertIn("T3 Code (com.t3tools.t3code)", res.stdout)
        self.assertIn("Antigravity (com.google.antigravity)", res.stdout)
        self.assertNotIn("Ghostty (com.mitchellh.ghostty)", res.stdout)
        self.assertNotIn("Obsidian (md.obsidian)", res.stdout)
        self.assertIn('open "x-apple.systempreferences:com.apple.Siri-Settings.extension"', res.stdout)
        self.assertIn("groundwork-dev-exclusions ack siri --all", res.stdout)

        status_res = self._run("status")
        self.assertEqual(status_res.returncode, 0, status_res.stderr)
        self.assertIn("groundwork-dev-exclusions ack siri --all", status_res.stdout)

        # Muting the rest makes it completely quiet.
        self._set_defaults({
            "com.apple.assistant.support": {"Assistant Enabled": 1},
            "com.apple.suggestions": {
                "SiriCanLearnFromAppBlacklist": [
                    "com.mitchellh.ghostty",
                    "com.t3tools.t3code",
                    "com.google.antigravity",
                    "md.obsidian",
                ],
            },
        })
        self.assertEqual(self._run("check", "--quiet").stdout, "")

    # --- 8. Doctor, Hook, and Update-run integration ---

    def test_groundwork_doctor_exclusions_section_is_readonly(self) -> None:
        local_bin = self.home / ".local/bin"
        local_bin.mkdir(parents=True)
        installed = local_bin / "groundwork-dev-exclusions"
        shutil.copy2(HELPER, installed)
        installed.chmod(0o755)
        (self.home / ".t3").mkdir()

        env = self._env(os_name="Darwin", extra={"GROUNDWORK_DOCTOR_OS": "Darwin"})
        res = subprocess.run(
            [self.bash, str(DOCTOR), "--exclusions"],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("== Developer & AI exclusions ==", res.stdout)
        self.assertIn("Time Machine still includes ~/.t3", res.stdout)
        self.assertIn("missing ~/.t3/.metadata_never_index", res.stdout)
        # Strictly read-only!
        self.assertFalse((self.home / ".t3/.metadata_never_index").exists())
        self.assertNotIn("tmutil addexclusion", "\n".join(self._log_lines()))

        # Linux doctor reports macOS-only cleanly.
        env_linux = self._env(os_name="Linux", extra={"GROUNDWORK_DOCTOR_OS": "Linux"})
        res_linux = subprocess.run(
            [self.bash, str(DOCTOR), "--exclusions"],
            env=env_linux,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(res_linux.returncode, 0, res_linux.stderr)
        self.assertIn("macOS-only", res_linux.stdout)

    def test_chezmoi_hook_and_update_runner_templates_render_and_gate_on_os(self) -> None:
        chezmoi = shutil.which("chezmoi")
        if not chezmoi:
            self.skipTest("chezmoi not on PATH")
        empty = self.root / "empty.toml"
        empty.write_text("", encoding="utf-8")

        chezmoi_env = self._env()
        chezmoi_dir = str(Path(chezmoi).parent)
        if chezmoi_dir not in chezmoi_env["PATH"].split(":"):
            chezmoi_env["PATH"] = f"{chezmoi_dir}:{chezmoi_env['PATH']}"

        for target_os, expect_call in (("darwin", True), ("linux", False)):
            data = {
                "name": "CI User",
                "email_personal": "ci@example.com",
                "email_work": "",
                "code_dir": "~/code",
                "reset_existing_configs": False,
                "password_manager": "bitwarden",
                "signingkey": "",
                "obsidian_vault_name": "ci",
                "game_dev": False,
                "release_posture": "current",
                "docker_backend": "colima",
                "headless": False,
                "xcode": False,
                "beta": False,
                "chezmoi": {
                    "os": target_os,
                    "arch": "arm64",
                    "osRelease": {"ID": "ubuntu"},
                    "workingTree": str(REPO),
                },
            }
            for template, expected, expect_for_os in (
                (HOOK, '"$HOME/.local/bin/groundwork-dev-exclusions" apply --quiet --no-advisories', expect_call),
                (RUNNER, 'if [[ "${platform:-}" == "darwin" && -x "$HOME/.local/bin/groundwork-dev-exclusions" ]]; then', True),
            ):
                rendered = subprocess.run(
                    [
                        chezmoi, "--config", str(empty), "--source", str(REPO),
                        "--destination", str(self.home), "--override-data", json.dumps(data),
                        "execute-template",
                    ],
                    input=template.read_text(encoding="utf-8"),
                    text=True,
                    capture_output=True,
                    check=False,
                    cwd=REPO,
                    env=chezmoi_env,
                )
                self.assertEqual(rendered.returncode, 0, rendered.stderr)
                self.assertEqual(expected in rendered.stdout, expect_for_os, (template.name, target_os))
                syntax = subprocess.run(
                    [self.bash, "-n"],
                    input=rendered.stdout,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(syntax.returncode, 0, syntax.stderr)


if __name__ == "__main__":
    unittest.main()

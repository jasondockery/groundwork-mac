#!/usr/bin/env python3
"""groundwork-disk-tidy and this engine's disk cleanup steps.

The rules live in core/disk-cleanup and have their own suite there. This proves
the engine's side: the rendered command, and each platform's steps running through
the real pinned core helper. Every tool that could change anything is a logging
fake on a closed PATH in a synthetic HOME. "Nothing changed" is proved by the
command log. Questions run on a real pseudo-terminal.
"""

import errno
import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import stat
import subprocess
import tempfile
import textwrap
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
TEMPLATE = REPO / "home/dot_local/bin/executable_groundwork-disk-tidy.tmpl"
STEPS = REPO / "home/dot_local/share/groundwork/lib/disk-tidy-steps.sh"
LOCK = REPO / "home/dot_local/lib/groundwork/update-lock.sh"
CORE_HELPER = REPO / "core/disk-cleanup/disk-cleanup.sh"

SYSTEM_TOOLS = (
    "awk bash cat cksum cut date df dirname du find grep head jq mkdir mktemp nice ps "
    "readlink rm rmdir sed sleep sort tail touch tr wc xargs"
).split()
SEARCH_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# Shapes from xcrun simctl on a real Mac.
RUNTIMES = {
    "OLD-IOS": {"state": "Ready", "deletable": True, "version": "18.9", "sizeBytes": 1073741824,
                "platformIdentifier": "com.apple.platform.iphonesimulator",
                "runtimeIdentifier": "com.apple.CoreSimulator.SimRuntime.iOS-18-9"},
    "NEW-IOS": {"state": "Ready", "deletable": True, "version": "18.10", "sizeBytes": 2147483648,
                "platformIdentifier": "com.apple.platform.iphonesimulator",
                "runtimeIdentifier": "com.apple.CoreSimulator.SimRuntime.iOS-18-10"},
    "OLD-BUILTIN": {"state": "Ready", "deletable": False, "version": "17.0", "sizeBytes": 1073741824,
                    "platformIdentifier": "com.apple.platform.iphonesimulator",
                    "runtimeIdentifier": "com.apple.CoreSimulator.SimRuntime.iOS-17-0"},
    "BROKEN-NEWER": {"state": "Unusable", "deletable": True, "version": "26.0", "sizeBytes": 1073741824,
                     "platformIdentifier": "com.apple.platform.iphonesimulator",
                     "runtimeIdentifier": "com.apple.CoreSimulator.SimRuntime.iOS-26-0"},
    "ONLY-WATCH": {"state": "Ready", "deletable": True, "version": "11.0", "sizeBytes": 1073741824,
                   "platformIdentifier": "com.apple.platform.watchsimulator",
                   "runtimeIdentifier": "com.apple.CoreSimulator.SimRuntime.watchOS-11-0"},
}

FAKE_XCRUN = r"""#!/bin/bash
printf 'xcrun %s\n' "$*" >>"$FAKE_LOG"
case "$*" in
  "--find simctl") [[ ! -f "$FAKE_STATE/no-simctl" ]] || exit 1; echo /fake/simctl ;;
  "simctl list --json devices") cat "$FAKE_STATE/devices.json" ;;
  "simctl runtime list --json") cat "$FAKE_STATE/runtimes.json" ;;
  "simctl delete unavailable") ;;
  "simctl runtime delete "*) ;;
  *) echo "fake xcrun: unexpected: $*" >&2; exit 99 ;;
esac
"""
FAKE_BREW = r"""#!/bin/bash
printf 'brew %s\n' "$*" >>"$FAKE_LOG"
echo "==> This operation would free approximately 1.2GB of disk space."
"""
FAKE_NPM = r"""#!/bin/bash
printf 'npm %s\n' "$*" >>"$FAKE_LOG"
case "$1 ${2:-}" in
  "config get") printf '%s\n' "$HOME/.npm" ;;
  "cache clean") ;;
  *) exit 99 ;;
esac
"""
FAKE_DOCKER = r"""#!/bin/bash
printf 'docker %s\n' "$*" >>"$FAKE_LOG"
case "$1 ${2:-}" in
  "context inspect") echo unix:///run/docker.sock ;;
  "info --format") echo 29.0.0 ;;
  "buildx version") echo v0.38 ;;
  "buildx inspect") printf 'Name: default\nDriver: docker\n' ;;
  "system df") printf 'Images|12|2|9GB|5GB (55%%)\nBuild Cache|40|0|7GB|7GB\n' ;;
  "image ls") echo sha256:aaa ;;
  "ps --all") echo c1 ;;
  "builder prune") printf 'Total:\t1.2GB\n' ;;
  "image prune") printf 'Total reclaimed space: 5GB\n' ;;
  *) exit 99 ;;
esac
"""
FAKE_SUDO = r"""#!/bin/bash
printf 'sudo %s\n' "$*" >>"$FAKE_LOG"
[[ "${1:-}" == -n ]] || { echo "fake sudo: would have asked for a password" >>"$FAKE_LOG"; exit 98; }
[[ -f "$FAKE_STATE/sudo-active" ]] || exit 1
"""
FAKE_FIND = r"""#!/bin/bash
case "$*" in
  *"/var/cache/apt/archives"*)
    [[ ! -f "$FAKE_STATE/apt-unreadable" ]] || exit 1
    cat "$FAKE_STATE/apt-debs"
    exit 0
    ;;
esac
exec REAL_FIND "$@"
"""


class Fixture(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        self.state = self.root / "state"
        self.tmp = self.root / "tmp"
        for folder in (self.home, self.bin, self.state, self.tmp):
            folder.mkdir()
        self.log = self.root / "log"
        self.log.touch()
        for tool in SYSTEM_TOOLS:
            found = shutil.which(tool, path=SEARCH_PATH)
            self.assertIsNotNone(found, tool)
            (self.bin / tool).symlink_to(found)
        self.env = {
            "HOME": str(self.home),
            "PATH": str(self.bin),
            "TMPDIR": str(self.tmp),
            "FAKE_LOG": str(self.log),
            "FAKE_STATE": str(self.state),
            "GROUNDWORK_DISK_NPM_CLEAN_MIB": "1",
            "GROUNDWORK_DISK_REPORT_DEADLINE_SECONDS": "20",
        }
        for name, body in (("brew", FAKE_BREW), ("npm", FAKE_NPM), ("docker", FAKE_DOCKER),
                           ("xcrun", FAKE_XCRUN), ("sudo", FAKE_SUDO)):
            self.tool(name, body)
        real_ps = shutil.which("ps", path=SEARCH_PATH)
        self.tool("ps", (
            '#!/bin/bash\nfor arg in "$@"; do\n  if [[ "$arg" == *command=* ]]; then\n'
            '    [[ ! -f "$FAKE_STATE/lanes" ]] || cat "$FAKE_STATE/lanes"\n    echo "  1 /sbin/init"\n    exit 0\n'
            f'  fi\ndone\nexec {real_ps} "$@"\n'
        ))
        (self.state / "devices.json").write_text(json.dumps(
            {"devices": {"iOS 15.0": [{"udid": "A", "name": "Gone", "isAvailable": False}],
                         "iOS 18.10": [{"udid": "B", "name": "Here", "isAvailable": True}]}}))
        (self.state / "runtimes.json").write_text(json.dumps(
            {key: {**value, "identifier": key} for key, value in RUNTIMES.items()}))
        self.fill(self.home / ".npm/_cacache/blob", 2048)
        self.fill(self.home / ".Trash/old.pdf", 8)
        lock_dir = self.home / ".local/lib/groundwork"
        lock_dir.mkdir(parents=True)
        shutil.copy(LOCK, lock_dir / "update-lock.sh")

    def tool(self, name, body):
        path = self.bin / name
        if path.exists() or path.is_symlink():
            path.unlink()
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def platform(self, system):
        self.tool("uname", f'#!/bin/bash\necho {system}\n')

    def fill(self, path, kib):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * (kib * 1024))

    def commands(self):
        return self.log.read_text().splitlines()

    def run_core(self, *args):
        return subprocess.run(
            [str(CORE_HELPER), "run", "--steps", str(STEPS), *args],
            env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
        )

    def run_pty(self, answers, before_answer=None):
        pid, master = pty.fork()
        if pid == 0:
            os.execve(str(CORE_HELPER), [str(CORE_HELPER), "run", "--steps", str(STEPS)], self.env)
        output = b""
        pending = list(answers)
        answered = 0
        deadline = time.monotonic() + 90
        try:
            while True:
                self.assertLess(time.monotonic(), deadline, output)
                ready, _, _ = select.select([master], [], [], 0.2)
                if ready:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError as error:
                        if error.errno == errno.EIO:
                            break
                        raise
                    if not chunk:
                        break
                    output += chunk
                if pending and output.count(b"[y/N] ") > answered:
                    if before_answer and answered in before_answer:
                        before_answer[answered]()
                    answered += 1
                    os.write(master, pending.pop(0))
        except AssertionError:
            os.kill(pid, signal.SIGKILL)
            raise
        finally:
            os.close(master)
        _, status = os.waitpid(pid, 0)
        return os.WEXITSTATUS(status), output.decode(errors="replace").replace("\r\n", "\n")


class MacStepsTest(Fixture):
    def setUp(self):
        super().setUp()
        self.platform("Darwin")

    def test_dry_run_shows_each_step_and_changes_nothing(self):
        self.fill(self.home / "Library/Application Support/MobileSync/Backup/one/db", 16)
        result = self.run_core("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn("It would free about 1.2GB.", out)
        self.assertIn(f"Would run: npm cache clean --force --cache {self.home}/.npm", out)
        self.assertIn("Would run: docker builder prune --all --force --filter until=168h", out)
        self.assertIn("Would run: xcrun simctl delete unavailable", out)
        self.assertIn("Would ask, then run: docker image prune --all --force", out)
        self.assertIn("1 simulator(s) that no installed Xcode can run.", out)
        self.assertIn("iPhone backups: ", out)
        self.assertIn("Finder manages these; cleanup never touches them.", out)
        for line in self.commands():
            self.assertNotRegex(line, r"(^| )(prune|delete)( |$)", line)
            self.assertNotIn("cache clean", line)
        self.assertIn("brew cleanup --prune=all --dry-run", self.commands())
        self.assertTrue((self.home / ".Trash/old.pdf").exists())

    def test_older_runtimes_compare_as_numbers_and_the_newest_stays(self):
        out = self.run_core("--dry-run").stdout
        # 18.9 is older than 18.10. The built-in stays because it is not deletable,
        # the only watchOS runtime is the newest, and an unusable one is not newest.
        self.assertIn("1 older runtime(s), 1.0 GiB: iOS 18.9.", out)
        self.assertNotIn("18.10.", out.split("Older simulator runtimes:")[1].splitlines()[0])

    def test_automatic_steps_without_a_terminal(self):
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        self.assertIn("xcrun simctl delete unavailable", commands)
        self.assertIn(f"npm cache clean --force --cache {self.home}/.npm", commands)
        self.assertIn("docker builder prune --all --force --filter until=168h", commands)
        self.assertFalse([c for c in commands if "runtime delete" in c])
        self.assertNotIn("docker image prune --all --force", commands)
        self.assertTrue((self.home / ".Trash/old.pdf").exists())

    def test_homebrew_is_left_to_groundwork_cleanup(self):
        result = self.run_core()
        self.assertIn("through groundwork-cleanup", result.stdout)
        self.assertEqual([c for c in self.commands() if c.startswith("brew ")], [])

    def test_yes_deletes_exactly_the_older_runtimes(self):
        code, out = self.run_pty([b"n\n", b"y\n", b"n\n"])
        self.assertEqual(code, 0, out)
        self.assertIn("Delete 1 older simulator runtime(s), 1.0 GiB: iOS 18.9?", out)
        self.assertEqual([c for c in self.commands() if "runtime delete" in c],
                         ["xcrun simctl runtime delete OLD-IOS"])
        self.assertIn("Older simulator runtimes: cleared. Removed 1 runtime(s).", out)

    def test_no_keeps_the_runtimes(self):
        code, out = self.run_pty([b"n\n", b"\n", b"n\n"])
        self.assertEqual(code, 0, out)
        self.assertEqual([c for c in self.commands() if "delete OLD" in c], [])

    def test_runtime_size_change_after_question_skips_deletion(self):
        def grow_old_runtime():
            changed = {key: {**value, "identifier": key} for key, value in RUNTIMES.items()}
            changed["OLD-IOS"]["sizeBytes"] = 2147483648
            (self.state / "runtimes.json").write_text(json.dumps(changed))

        code, out = self.run_pty([b"n\n", b"y\n", b"n\n"], before_answer={1: grow_old_runtime})
        self.assertEqual(code, 0, out)
        self.assertIn("Delete 1 older simulator runtime(s), 1.0 GiB: iOS 18.9?", out)
        self.assertEqual([c for c in self.commands() if "runtime delete" in c], [])
        self.assertIn("changed after the question", out)

    def test_leading_dash_runtime_identifier_is_rejected(self):
        bad_runtimes = {
            "--all": {**RUNTIMES["OLD-IOS"], "identifier": "--all"},
            "NEW-IOS": {**RUNTIMES["NEW-IOS"], "identifier": "NEW-IOS"},
        }
        (self.state / "runtimes.json").write_text(json.dumps(bad_runtimes))
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Older simulator runtimes: not available", result.stdout)
        self.assertIn("simctl returned a runtime list that could not be read", result.stdout)
        self.assertEqual([c for c in self.commands() if "runtime delete" in c], [])

    def test_unreadable_simctl_output_deletes_nothing(self):
        for devices, runtimes in (
            ("not json", "not json"),
            ("[]", "[]"),
            ('{"devices": null}', '{"x": {"state": "Ready", "version": "beta", "platformIdentifier": "p"}}'),
        ):
            (self.state / "devices.json").write_text(devices)
            (self.state / "runtimes.json").write_text(runtimes)
            self.log.write_text("")
            result = self.run_core()
            self.assertIn("Unavailable simulators: not available", result.stdout, devices)
            self.assertIn("Older simulator runtimes: not available", result.stdout, runtimes)
            self.assertNotIn("xcrun simctl delete unavailable", self.commands(), devices)

    def test_no_xcode_is_reported(self):
        (self.state / "no-simctl").touch()
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Xcode's simctl is not installed", result.stdout)
        self.assertEqual([c for c in self.commands() if "simctl delete" in c], [])

    def test_xcode_first_launch_skips_both_simulator_steps_immediately(self):
        self.tool("xcodebuild", (
            '#!/bin/bash\n'
            'printf "xcodebuild %s\\n" "$*" >>"$FAKE_LOG"\n'
            'exit 69\n'
        ))
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = "Xcode needs first-launch setup: sudo xcodebuild -runFirstLaunch"
        self.assertEqual(result.stdout.count(expected), 2, result.stdout)
        commands = self.commands()
        self.assertEqual(
            [c for c in commands if c.startswith("xcodebuild")],
            ["xcodebuild -checkFirstLaunchStatus"],
        )
        self.assertFalse([c for c in commands if "simctl list" in c or "simctl runtime" in c])
        self.assertFalse([c for c in commands if "simctl delete" in c])

    def test_xcode_first_launch_passing_runs_simulator_steps(self):
        self.tool("xcodebuild", (
            '#!/bin/bash\n'
            'printf "xcodebuild %s\\n" "$*" >>"$FAKE_LOG"\n'
            'exit 0\n'
        ))
        result = self.run_core("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Would run: xcrun simctl delete unavailable", result.stdout)
        self.assertIn("1 older runtime(s), 1.0 GiB: iOS 18.9.", result.stdout)
        self.assertEqual(
            [c for c in self.commands() if c.startswith("xcodebuild")],
            ["xcodebuild -checkFirstLaunchStatus"],
        )

    def test_simctl_failure_memoizes_and_skips_second_simulator_step(self):
        self.tool("xcrun", r"""#!/bin/bash
printf 'xcrun %s\n' "$*" >>"$FAKE_LOG"
case "$*" in
  "--find simctl") echo /fake/simctl ;;
  "simctl list --json devices") exit 1 ;;
  *) echo "unexpected: $*" >&2; exit 99 ;;
esac
""")
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("simctl could not list its devices", result.stdout)
        self.assertIn("simctl failed earlier in this run", result.stdout)
        commands = self.commands()
        self.assertIn("xcrun simctl list --json devices", commands)
        self.assertNotIn("xcrun simctl runtime list --json", commands)

    def test_simctl_timeout_memoizes_and_skips_second_simulator_step(self):
        self.env["GROUNDWORK_DISK_OBSERVE_DEADLINE_SECONDS"] = "1"
        self.tool("xcrun", r"""#!/bin/bash
printf 'xcrun %s\n' "$*" >>"$FAKE_LOG"
case "$*" in
  "--find simctl") echo /fake/simctl ;;
  "simctl list --json devices") sleep 10 ;;
  *) echo "unexpected: $*" >&2; exit 99 ;;
esac
""")
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("simctl timed out listing its devices", result.stdout)
        self.assertIn("simctl timed out earlier in this run", result.stdout)
        commands = self.commands()
        self.assertIn("xcrun simctl list --json devices", commands)
        self.assertNotIn("xcrun simctl runtime list --json", commands)

    def test_a_test_run_stands_the_simulator_steps_down(self):
        (self.state / "lanes").write_text("  20 pnpm test\n")
        result = self.run_core()
        self.assertIn("Unavailable simulators: skipped because test processes are running", result.stdout)
        self.assertIn("Older simulator runtimes: not offered because", result.stdout)
        self.assertEqual([c for c in self.commands() if c.startswith(("xcrun", "npm", "docker"))], [])

    def test_shared_v0_20_steps_mise_and_t3_scratch_are_wired(self):
        mise_cache = self.home / "Library/Caches/mise"
        self.fill(mise_cache / "archive.tar.gz", 32)
        stale_entry = self.home / ".t3/scratch/old-session"
        self.fill(stale_entry / "note.txt", 16)
        old_time = time.time() - (10 * 86400)
        os.utime(stale_entry / "note.txt", (old_time, old_time))
        os.utime(stale_entry, (old_time, old_time))

        self.tool("mise", (
            '#!/bin/bash\n'
            'printf "mise %s\\n" "$*" >>"$FAKE_LOG"\n'
            'case "$*" in\n'
            '  "which "*) exit 1 ;;\n'
            '  "cache path") printf "%s\\n" "$HOME/Library/Caches/mise" ;;\n'
            '  "cache clear") rm -rf "$HOME/Library/Caches/mise"/* ;;\n'
            '  *) exit 99 ;;\n'
            'esac\n'
        ))
        self.tool("pnpm", (
            '#!/bin/bash\n'
            'printf "pnpm %s\\n" "$*" >>"$FAKE_LOG"\n'
            'case "$*" in\n'
            '  "store path") printf "%s\\n" "$HOME/Library/pnpm/store/v10" ;;\n'
            '  *) exit 99 ;;\n'
            'esac\n'
        ))

        dry = self.run_core("--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("Would run: mise cache clear", dry.stdout)
        self.assertIn("T3 Code scratch:", dry.stdout)
        self.assertIn("prune 1 stale entry(s) under ~/.t3/scratch", dry.stdout)
        self.assertNotIn("pnpm store:", dry.stdout)
        self.assertNotIn("mise cache clear", self.commands())
        self.assertNotIn("pnpm store prune", self.commands())
        self.assertTrue(stale_entry.exists())

        self.log.write_text("")
        run = self.run_core()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("mise cache clear", self.commands())
        self.assertNotIn("pnpm store prune", self.commands())
        self.assertFalse(stale_entry.exists())

    def test_test_run_stands_mise_step_down(self):
        (self.state / "lanes").write_text("  20 pnpm test\n")
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("mise cache: skipped because test processes are running", result.stdout)


class LinuxStepsTest(Fixture):
    def setUp(self):
        super().setUp()
        self.platform("Linux")
        self.tool("apt-get", '#!/bin/bash\nprintf "apt-get %s\\n" "$*" >>"$FAKE_LOG"\n')
        real_find = shutil.which("find", path=SEARCH_PATH)
        self.tool("find", FAKE_FIND.replace("REAL_FIND", real_find))
        (self.state / "apt-debs").write_text("2048\n2048\n")

    def test_runs_apt_clean_only_while_permission_is_active(self):
        (self.state / "sudo-active").touch()
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("apt cache: 4.0 MiB of downloaded packages", result.stdout)
        self.assertIn("sudo -n apt-get clean", self.commands())

    def test_never_asks_for_a_password(self):
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("cleanup never asks for it. To clear them: sudo apt-get clean", result.stdout)
        sudo = [c for c in self.commands() if c.startswith("sudo")]
        self.assertEqual(sudo, ["sudo -n true"])
        self.assertNotIn("would have asked", self.log.read_text())

    def test_empty_and_unreadable_apt_caches(self):
        (self.state / "apt-debs").write_text("")
        self.assertIn("the apt cache is empty", self.run_core().stdout)
        (self.state / "apt-unreadable").touch()
        self.assertIn("the apt cache could not be read", self.run_core().stdout)
        self.assertEqual([c for c in self.commands() if c.startswith("sudo")], [])

    def test_a_linux_without_apt_has_no_apt_step(self):
        (self.bin / "apt-get").unlink()
        self.assertNotIn("apt cache", self.run_core().stdout)

    def test_no_mac_steps_and_the_freedesktop_trash(self):
        trash = self.home / ".local/share/Trash"
        self.fill(trash / "files/old.txt", 8)
        result = self.run_core("--dry-run")
        self.assertNotIn("simulator", result.stdout.lower())
        self.assertNotIn("iPhone", result.stdout)
        self.assertEqual([c for c in self.commands() if c.startswith("xcrun")], [])
        self.assertRegex(result.stdout, r"Trash: 1 item\(s\), \d+ KiB in all\.")
        (self.bin / "brew").unlink()
        self.assertIn("Homebrew: nothing to clear (Homebrew is not installed).", self.run_core("--dry-run").stdout)


class LockTest(Fixture):
    def setUp(self):
        super().setUp()
        self.platform("Darwin")
        self.lock_dir = self.home / ".local/state/groundwork/update-all.lock"

    def holder(self):
        """A live process that holds the machine lock, as an update would."""
        script = textwrap.dedent(f"""\
            source {self.home}/.local/lib/groundwork/update-lock.sh
            groundwork_lock_acquire update-all || exit 1
            echo held
            exec sleep 60
            """)
        process = subprocess.Popen(["/bin/bash", "-c", script], env=self.env,
                                   stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline().strip(), "held")
        process.stdout.close()
        return process

    def test_a_running_update_holds_every_change_back(self):
        self.holder()
        result = self.run_core()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped because another Groundwork maintenance run holds the lock", result.stdout)
        self.assertIn("Disk report", result.stdout)
        self.assertFalse([c for c in self.commands() if "cache clean" in c])
        self.assertFalse([c for c in self.commands() if "prune" in c or "simctl delete" in c])

    def test_two_changes_in_one_run_each_get_the_lock_and_it_is_released(self):
        code, out = self.run_pty([b"y\n", b"n\n", b"n\n"])
        self.assertEqual(code, 0, out)
        self.assertNotIn("holds the lock", out)
        self.assertNotIn("inherited update lock", out)
        self.assertIn(f"npm cache clean --force --cache {self.home}/.npm", self.commands())
        self.assertIn("docker image prune --all --force", self.commands())
        self.assertEqual(list(self.lock_dir.parent.glob("update-all.lock*")) if self.lock_dir.parent.exists() else [], [])

    def test_a_dry_run_ignores_a_held_lock(self):
        self.holder()
        result = self.run_core("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("holds the lock", result.stdout)


class CommandTest(Fixture):
    def setUp(self):
        super().setUp()
        self.platform("Darwin")
        self.command = self.home / ".local/bin/groundwork-disk-tidy"
        self.command.parent.mkdir(parents=True)
        self.render(REPO)
        steps = self.home / ".local/share/groundwork/lib"
        steps.mkdir(parents=True)
        shutil.copy(STEPS, steps / "disk-tidy-steps.sh")
        self.tool_platform("darwin")

    def tool_platform(self, value):
        path = self.home / ".local/bin/groundwork-platform"
        path.write_text(f"#!/bin/bash\necho {value}\n")
        path.chmod(0o755)

    def render(self, tree):
        chezmoi = shutil.which("chezmoi", path=SEARCH_PATH) or shutil.which("chezmoi")
        self.assertIsNotNone(chezmoi, "chezmoi renders this template")
        destination = self.root / "dest"
        destination.mkdir(exist_ok=True)
        empty = self.root / "empty.toml"
        empty.write_text("")
        data = {"chezmoi": {"os": "darwin", "arch": "arm64", "workingTree": str(tree)}}
        rendered = subprocess.run(
            [chezmoi, "--config", str(empty), "--source", str(REPO), "--destination", str(destination),
             "--override-data", json.dumps(data), "execute-template"],
            input=TEMPLATE.read_text(), text=True, capture_output=True, cwd=REPO,
            env={**os.environ, "HOME": str(self.home)},
        )
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        self.command.write_text(rendered.stdout)
        self.command.chmod(0o755)

    def run_command(self, *args, env=None):
        return subprocess.run(
            ["/bin/bash", str(self.command), *args], env={**self.env, **(env or {})},
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
        )

    def test_rendered_command_passes_syntax(self):
        self.assertEqual(subprocess.run(["/bin/bash", "-n", str(self.command)]).returncode, 0)

    def test_help_and_bad_usage_run_nothing(self):
        result = self.run_command("--help")
        self.assertEqual(result.returncode, 0)
        for text in ("--dry-run", "--report-only", "--test-runs", "Never touched", "15%"):
            self.assertIn(text, result.stdout)
        for args in (("--yes",), ("extra",), ("--dry-run", "--report-only"), ("--test-runs", "--dry-run")):
            self.assertEqual(self.run_command(*args).returncode, 64, args)
        self.assertEqual(self.commands(), [])

    def test_dry_run_and_report_only_reach_the_helper(self):
        out = self.run_command("--dry-run").stdout
        self.assertIn("dry run: nothing is changed", out)
        self.assertIn("Would run: xcrun simctl delete unavailable", out)
        self.assertNotIn("xcrun simctl delete unavailable", self.commands())
        self.log.write_text("")
        out = self.run_command("--report-only").stdout
        self.assertIn("Disk report", out)
        self.assertNotIn("Automatic", out)
        self.assertEqual(self.commands(), [])

    def test_a_plain_run_cleans(self):
        result = self.run_command()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("xcrun simctl delete unavailable", self.commands())

    def test_test_runs_statuses(self):
        self.assertEqual(self.run_command("--test-runs").returncode, 10)
        (self.state / "lanes").write_text("  20 pnpm test\n")
        result = self.run_command("--test-runs")
        self.assertEqual(result.returncode, 0)
        self.assertIn("package manager test (pid 20)", result.stdout)

    def test_a_missing_core_changes_nothing_and_cannot_read_as_no_test_runs(self):
        self.render(self.root / "no-such-tree")
        for args in ((), ("--dry-run",), ("--test-runs",)):
            result = self.run_command(*args)
            self.assertEqual(result.returncode, 69, args)
            self.assertIn("shared helper is missing", result.stderr)
        self.assertEqual(self.commands(), [])

    def test_a_missing_steps_file_changes_nothing(self):
        (self.home / ".local/share/groundwork/lib/disk-tidy-steps.sh").unlink()
        self.assertEqual(self.run_command().returncode, 69)
        self.assertEqual(self.commands(), [])

    def test_an_unsupported_platform_changes_nothing(self):
        for platform in ("unknown", "wsl1", "wsl-unknown"):
            self.tool_platform(platform)
            result = self.run_command()
            self.assertEqual(result.returncode, 1, platform)
            self.assertIn("Nothing was changed", result.stderr)
        self.assertEqual(self.commands(), [])

    def test_refuses_to_clean_inside_a_maintenance_run_but_may_report(self):
        env = {"GROUNDWORK_UPDATE_LOCK_HELD": "1", "GROUNDWORK_UPDATE_LOCK_TOKEN": "x"}
        result = self.run_command(env=env)
        self.assertEqual(result.returncode, 75)
        self.assertEqual(self.commands(), [])
        self.assertIn("Disk report", self.run_command("--report-only", env=env).stdout)


class ContractTest(unittest.TestCase):
    def test_the_core_pin_carries_the_helper(self):
        self.assertTrue(CORE_HELPER.is_file(), "the pinned core must carry disk-cleanup/")
        self.assertTrue(os.access(CORE_HELPER, os.X_OK))

    def test_docs_name_the_command(self):
        catalog = (REPO / "home/dot_local/share/groundwork/commands.tsv").read_text()
        self.assertIn("groundwork-disk-tidy", catalog)
        self.assertIn("groundwork-disk-tidy", (REPO / "specs/storage-hygiene.md").read_text())
        self.assertIn("groundwork-disk-tidy", (REPO / "home/dot_local/bin/executable_update-all").read_text())


if __name__ == "__main__":
    unittest.main()

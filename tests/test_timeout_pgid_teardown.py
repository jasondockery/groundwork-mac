#!/usr/bin/env python3
"""Regression tests proving timeout helpers reap whole process groups (-pgid)
with SIGSTOP -> SIGKILL, leaving no TERM-ignoring grandchild behind.
"""

from __future__ import annotations

import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
BASH = "/bin/bash" if Path("/bin/bash").is_file() else (shutil.which("bash") or "bash")


def _extract_function(source: str, name: str) -> str:
    pattern = re.compile(rf"^[ \t]*{re.escape(name)}\(\)\s*\{{", re.MULTILINE)
    match = pattern.search(source)
    if not match:
        raise AssertionError(f"could not locate function {name}()")
    lines = source[match.start() :].splitlines(keepends=True)
    collected: list[str] = []
    depth = 0
    for line in lines:
        collected.append(line)
        code = re.sub(r"(^|\s)#.*$", "", line)
        depth += code.count("{") - code.count("}")
        if depth == 0:
            break
    if depth != 0:
        raise AssertionError(f"unbalanced braces while extracting {name}()")
    return "".join(collected)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    ps = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    state = ps.stdout.strip()
    return bool(state) and not state.startswith("Z")


class TimeoutProcessGroupTeardownTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="gw-pgid-teardown-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.stray_pids: list[int] = []
        self.addCleanup(self._reap_strays)

    def _reap_strays(self) -> None:
        for pid in self.stray_pids:
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass

    def _assert_pid_gone(self, pid: int, label: str) -> None:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not _pid_alive(pid):
                return
            time.sleep(0.05)
        self.fail(f"{label}: grandchild PID {pid} survived process-group timeout teardown")

    def test_groundwork_github_ssh_run_bounded_reaps_term_ignoring_grandchild(self) -> None:
        source = (REPO / "home/dot_local/bin/executable_groundwork-github-ssh").read_text(encoding="utf-8")
        fn = _extract_function(source, "run_bounded")
        self.assertIn('kill -STOP -- "-$pgid"', fn)
        self.assertIn('kill -KILL -- "-$pgid"', fn)

        child_script = self.root / "spawn-grandchild.sh"
        grandchild_pid_file = self.root / "grandchild.pid"
        child_script.write_text(
            "#!/usr/bin/env bash\n"
            "trap '' TERM\n"
            "(trap '' TERM; while :; do sleep 1; done) &\n"
            f'printf "%s\\n" "$!" >"{grandchild_pid_file}"\n'
            "while :; do sleep 1; done\n",
            encoding="utf-8",
        )
        child_script.chmod(0o755)

        driver = self.root / "driver-ghssh.sh"
        driver.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f"{fn}\n"
            f'run_bounded 1 "{self.root}/out" "{child_script}"\n',
            encoding="utf-8",
        )
        driver.chmod(0o755)
        proc = subprocess.run([BASH, str(driver)], capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual(proc.returncode, 124, proc.stderr)
        self.assertTrue(grandchild_pid_file.is_file(), "fixture never spawned grandchild")
        grandchild_pid = int(grandchild_pid_file.read_text(encoding="utf-8").strip())
        self.stray_pids.append(grandchild_pid)
        self._assert_pid_gone(grandchild_pid, "groundwork-github-ssh run_bounded")

    def test_checkout_core_reaps_term_ignoring_grandchild_on_timeout(self) -> None:
        helper = REPO / "home/dot_local/share/groundwork/lib/checkout-core.sh"
        source = helper.read_text(encoding="utf-8")
        self.assertIn('kill -STOP -- "-$child_pgid"', source)
        self.assertIn('kill -KILL -- "-$child_pgid"', source)

        repo = self.root / "repo"
        repo.mkdir()
        (repo / ".git").mkdir()
        (repo / ".gitmodules").write_text('[submodule "core"]\n\tpath = core\n', encoding="utf-8")

        fake_bin = self.root / "fake-bin"
        fake_bin.mkdir()
        grandchild_pid_file = self.root / "git-grandchild.pid"
        real_git = shutil.which("git")
        assert real_git is not None
        fake_git = fake_bin / "git"
        fake_git.write_text(
            "#!/usr/bin/env bash\n"
            'for arg in "$@"; do\n'
            '  if [[ "$arg" == "submodule" ]]; then\n'
            "    trap '' TERM\n"
            "    (trap '' TERM; while :; do sleep 1; done) &\n"
            f'    printf "%s\\n" "$!" >"{grandchild_pid_file}"\n'
            "    while :; do sleep 1; done\n"
            "  fi\n"
            "done\n"
            f'exec "{real_git}" "$@"\n',
            encoding="utf-8",
        )
        fake_git.chmod(0o755)

        env = dict(
            os.environ,
            PATH=f"{fake_bin}:{os.environ['PATH']}",
            GROUNDWORK_CORE_CHECKOUT_DEADLINE_SECONDS="1",
        )
        proc = subprocess.run(
            [BASH, str(helper), str(repo)],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 124, proc.stderr)
        self.assertTrue(grandchild_pid_file.is_file(), "fake git never spawned grandchild")
        grandchild_pid = int(grandchild_pid_file.read_text(encoding="utf-8").strip())
        self.stray_pids.append(grandchild_pid)
        self._assert_pid_gone(grandchild_pid, "checkout-core.sh")

    def test_brave_intact_reaps_term_ignoring_grandchild_on_timeout(self) -> None:
        source = (REPO / "home/dot_local/bin/executable_groundwork-brave-browser").read_text(encoding="utf-8")
        fn = _extract_function(source, "brave_intact")
        self.assertIn('kill -STOP -- "-$pgid"', fn)
        self.assertIn('kill -KILL -- "-$pgid"', fn)

        app = self.root / "apps" / "Brave Browser.app" / "Contents"
        app.mkdir(parents=True)
        (app / "Info.plist").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            "<plist version=\"1.0\"><dict><key>CFBundleShortVersionString</key>"
            "<string>1.0</string></dict></plist>\n",
            encoding="utf-8",
        )
        fake_bin = self.root / "brave-bin"
        fake_bin.mkdir()
        grandchild_pid_file = self.root / "codesign-grandchild.pid"
        fake_codesign = fake_bin / "codesign"
        fake_codesign.write_text(
            "#!/usr/bin/env bash\n"
            "trap '' TERM\n"
            "(trap '' TERM; while :; do sleep 1; done) &\n"
            f'printf "%s\\n" "$!" >"{grandchild_pid_file}"\n'
            "while :; do sleep 1; done\n",
            encoding="utf-8",
        )
        fake_codesign.chmod(0o755)

        driver = self.root / "driver-brave.sh"
        driver.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f'applications_dir="{self.root}/apps"\n'
            f'export PATH="{fake_bin}:$PATH"\n'
            "export GROUNDWORK_BRAVE_CHECK_TIMEOUT=1\n"
            f"{fn}\n"
            "brave_intact\n",
            encoding="utf-8",
        )
        driver.chmod(0o755)
        proc = subprocess.run([BASH, str(driver)], capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertTrue(grandchild_pid_file.is_file(), "fake codesign never spawned grandchild")
        grandchild_pid = int(grandchild_pid_file.read_text(encoding="utf-8").strip())
        self.stray_pids.append(grandchild_pid)
        self._assert_pid_gone(grandchild_pid, "groundwork-brave-browser brave_intact")

    def _wait_for_nonempty_file(self, path: Path, timeout: float = 10.0) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if path.is_file():
                text = path.read_text(encoding="utf-8").strip()
                if text:
                    return text
            time.sleep(0.05)
        self.fail(f"timed out waiting for non-empty {path}")

    def test_groundwork_github_ssh_run_bounded_tears_down_group_on_signals_and_restores_traps(self) -> None:
        source = (REPO / "home/dot_local/bin/executable_groundwork-github-ssh").read_text(encoding="utf-8")
        fn = _extract_function(source, "run_bounded")
        self.assertIn('"$@" </dev/null >"$out" 2>&1 &', fn)

        for sig, expected_rc in ((signal.SIGINT, 130), (signal.SIGTERM, 143)):
            with self.subTest(signal=sig.name):
                case_dir = self.root / f"ghssh-{sig.name.lower()}"
                case_dir.mkdir()
                grandchild_pid_file = case_dir / "grandchild.pid"
                trap_state_file = case_dir / "traps.txt"
                child_script = case_dir / "spawn-grandchild.sh"
                child_script.write_text(
                    "#!/usr/bin/env bash\n"
                    "trap '' TERM\n"
                    "(trap '' TERM; while :; do sleep 1; done) &\n"
                    f'printf "%s\\n" "$!" >"{grandchild_pid_file}"\n'
                    "while :; do sleep 1; done\n",
                    encoding="utf-8",
                )
                child_script.chmod(0o755)
                driver = case_dir / "driver.sh"
                driver.write_text(
                    "#!/usr/bin/env bash\n"
                    "set -euo pipefail\n"
                    f"{fn}\n"
                    'trap "echo caller_int" INT\n'
                    'trap "echo caller_term" TERM\n'
                    'before="$(trap -p HUP INT TERM)"\n'
                    "rc=0\n"
                    f'run_bounded 30 "{case_dir}/out" "{child_script}" || rc=$?\n'
                    'after="$(trap -p HUP INT TERM)"\n'
                    f'printf "rc=%s\\nmatch=%s\\n" "$rc" "$([[ "$before" == "$after" ]] && echo yes || echo no)" >"{trap_state_file}"\n'
                    'exit "$rc"\n',
                    encoding="utf-8",
                )
                driver.chmod(0o755)
                proc = subprocess.Popen(
                    [BASH, str(driver)],
                    start_new_session=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                try:
                    grandchild_pid = int(self._wait_for_nonempty_file(grandchild_pid_file))
                    self.stray_pids.append(grandchild_pid)
                    os.kill(proc.pid, sig)
                    stdout, stderr = proc.communicate(timeout=10)
                except BaseException:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    raise
                self.assertEqual(proc.returncode, expected_rc, f"stdout={stdout!r} stderr={stderr!r}")
                self._assert_pid_gone(grandchild_pid, f"groundwork-github-ssh run_bounded ({sig.name})")
                state = trap_state_file.read_text(encoding="utf-8")
                self.assertIn(f"rc={expected_rc}", state)
                self.assertIn("match=yes", state, f"caller traps were not restored: {state!r}")

    def test_brave_intact_tears_down_group_on_signals_and_restores_traps(self) -> None:
        source = (REPO / "home/dot_local/bin/executable_groundwork-brave-browser").read_text(encoding="utf-8")
        fn = _extract_function(source, "brave_intact")
        self.assertIn('codesign --verify --deep --strict "$app" </dev/null >/dev/null 2>&1 &', fn)

        app = self.root / "sig-apps" / "Brave Browser.app" / "Contents"
        app.mkdir(parents=True)
        (app / "Info.plist").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            "<plist version=\"1.0\"><dict><key>CFBundleShortVersionString</key>"
            "<string>1.0</string></dict></plist>\n",
            encoding="utf-8",
        )

        for sig, expected_rc in ((signal.SIGINT, 130), (signal.SIGTERM, 143)):
            with self.subTest(signal=sig.name):
                case_dir = self.root / f"brave-{sig.name.lower()}"
                case_dir.mkdir()
                fake_bin = case_dir / "bin"
                fake_bin.mkdir()
                grandchild_pid_file = case_dir / "grandchild.pid"
                trap_state_file = case_dir / "traps.txt"
                fake_codesign = fake_bin / "codesign"
                fake_codesign.write_text(
                    "#!/usr/bin/env bash\n"
                    "trap '' TERM\n"
                    "(trap '' TERM; while :; do sleep 1; done) &\n"
                    f'printf "%s\\n" "$!" >"{grandchild_pid_file}"\n'
                    "while :; do sleep 1; done\n",
                    encoding="utf-8",
                )
                fake_codesign.chmod(0o755)
                driver = case_dir / "driver.sh"
                driver.write_text(
                    "#!/usr/bin/env bash\n"
                    "set -euo pipefail\n"
                    f'applications_dir="{self.root}/sig-apps"\n'
                    f'export PATH="{fake_bin}:$PATH"\n'
                    "export GROUNDWORK_BRAVE_CHECK_TIMEOUT=30\n"
                    f"{fn}\n"
                    'trap "echo caller_int" INT\n'
                    'trap "echo caller_term" TERM\n'
                    'before="$(trap -p HUP INT TERM)"\n'
                    "rc=0\n"
                    "brave_intact || rc=$?\n"
                    'after="$(trap -p HUP INT TERM)"\n'
                    f'printf "rc=%s\\nmatch=%s\\n" "$rc" "$([[ "$before" == "$after" ]] && echo yes || echo no)" >"{trap_state_file}"\n'
                    'exit "$rc"\n',
                    encoding="utf-8",
                )
                driver.chmod(0o755)
                proc = subprocess.Popen(
                    [BASH, str(driver)],
                    start_new_session=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                try:
                    grandchild_pid = int(self._wait_for_nonempty_file(grandchild_pid_file))
                    self.stray_pids.append(grandchild_pid)
                    os.kill(proc.pid, sig)
                    stdout, stderr = proc.communicate(timeout=10)
                except BaseException:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    raise
                self.assertEqual(proc.returncode, expected_rc, f"stdout={stdout!r} stderr={stderr!r}")
                self._assert_pid_gone(grandchild_pid, f"brave_intact ({sig.name})")
                state = trap_state_file.read_text(encoding="utf-8")
                self.assertIn(f"rc={expected_rc}", state)
                self.assertIn("match=yes", state, f"caller traps were not restored: {state!r}")

    def test_groundwork_github_ssh_run_bounded_does_not_sigttin_on_tty(self) -> None:
        source = (REPO / "home/dot_local/bin/executable_groundwork-github-ssh").read_text(encoding="utf-8")
        fn = _extract_function(source, "run_bounded")
        # A child that reads stdin in a background process group under set -m
        # would stop on SIGTTIN if FD 0 were still the controlling TTY.
        probe = self.root / "read-stdin.sh"
        probe.write_text(
            "#!/usr/bin/env bash\n"
            "IFS= read -r _ || true\n"
            "echo READ_DONE\n",
            encoding="utf-8",
        )
        probe.chmod(0o755)
        driver = self.root / "tty-driver.sh"
        driver.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f"{fn}\n"
            f'run_bounded 5 "{self.root}/tty.out" "{probe}"\n',
            encoding="utf-8",
        )
        driver.chmod(0o755)

        master_fd, slave_fd = pty.openpty()
        try:
            proc = subprocess.Popen(
                [BASH, str(driver)],
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                start_new_session=True,
                close_fds=True,
            )
        finally:
            os.close(slave_fd)
        try:
            deadline = time.monotonic() + 8.0
            while proc.poll() is None and time.monotonic() < deadline:
                ready, _, _ = select.select([master_fd], [], [], 0.1)
                if not ready:
                    continue
                try:
                    chunk = os.read(master_fd, 4096)
                except OSError:
                    # Linux returns EIO once the last slave FD closes, which can
                    # happen before the exiting driver is reapable; keep waiting.
                    chunk = b""
                if not chunk:
                    try:
                        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
                    except subprocess.TimeoutExpired:
                        pass
                    break
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
                self.fail("run_bounded hung on controlling TTY (likely SIGTTIN without </dev/null)")
            self.assertEqual(proc.returncode, 0)
            self.assertIn("READ_DONE", (self.root / "tty.out").read_text(encoding="utf-8"))
        finally:
            os.close(master_fd)

    def test_shared_runners_freeze_group_before_sigkill(self) -> None:
        checks = [
            (
                "home/dot_local/share/groundwork/lib/maintenance-runner.sh",
                'bounded_kill "$child" "$pgid" STOP',
                'bounded_kill "$child" "$pgid" KILL',
            ),
            (
                "home/dot_local/share/groundwork/lib/brew-output.sh",
                'kill -STOP "-$pgid"',
                'kill -KILL "-$pgid"',
            ),
            (
                "scripts/run-yazi-manual-acceptance",
                'kill -STOP -- "-$yazi_pid"',
                'kill -KILL -- "-$yazi_pid"',
            ),
            (
                "scripts/ci_receipt.py",
                'getattr(signal, "SIGSTOP", None)',
                'getattr(signal, "SIGKILL", None)',
            ),
        ]
        for rel, stop_pat, kill_pat in checks:
            text = (REPO / rel).read_text(encoding="utf-8")
            stop_idx = text.find(stop_pat)
            kill_idx = text.find(kill_pat)
            self.assertNotEqual(stop_idx, -1, f"{rel} missing SIGSTOP before SIGKILL")
            self.assertNotEqual(kill_idx, -1, f"{rel} missing SIGKILL")
            self.assertLess(stop_idx, kill_idx, f"{rel} must send SIGSTOP before SIGKILL")

        # In scripts/run-validation-deadline, stop_group and force_stop_group run in the
        # outer supervisor and freeze the child group before SIGKILL; the in-group
        # _terminate_owned_group_after_owner_death must NOT SIGSTOP its own group.
        deadline_src = (REPO / "scripts/run-validation-deadline").read_text(encoding="utf-8")
        for fn_name in ("stop_group", "force_stop_group"):
            match = re.search(rf"^def {fn_name}\(.*?(?=^def |\Z)", deadline_src, re.MULTILINE | re.DOTALL)
            self.assertIsNotNone(match, f"could not locate {fn_name} in scripts/run-validation-deadline")
            body = match.group(0)
            stop_idx = body.find("os.killpg(process_group, signal.SIGSTOP)")
            kill_idx = body.find("os.killpg(process_group, signal.SIGKILL)")
            self.assertNotEqual(stop_idx, -1, f"{fn_name} missing SIGSTOP")
            self.assertNotEqual(kill_idx, -1, f"{fn_name} missing SIGKILL")
            self.assertLess(stop_idx, kill_idx, f"{fn_name} must send SIGSTOP before SIGKILL")
            self.assertIn("except (ProcessLookupError, PermissionError):", body)
        checkout_src = (REPO / "home/dot_local/share/groundwork/lib/checkout-core.sh").read_text(encoding="utf-8")
        self.assertIn('submodule update --init -- core </dev/null &', checkout_src)
        owner_death = re.search(
            r"^def _terminate_owned_group_after_owner_death\(.*?(?=^def |\Z)",
            deadline_src,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(owner_death)
        self.assertNotIn("signal.SIGSTOP", owner_death.group(0))


if __name__ == "__main__":
    unittest.main()

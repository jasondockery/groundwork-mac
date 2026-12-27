#!/usr/bin/env python3
"""Regression tests for tmux cleanup traps in scripts/validate-groundwork.

Proves that interrupted (SIGINT/SIGTERM), failing, or subshell-failing runs of
the groundwork-configure tmux helpers (groundwork-gcm-* / groundwork-gcf-*)
clean up every tmux server they create without clobbering the existing EXIT
trap, under /bin/bash (Apple Bash 3.2 on macOS, bash on Linux).
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
VALIDATOR = REPO / "scripts/validate-groundwork"
BASH = "/bin/bash" if Path("/bin/bash").is_file() else (shutil.which("bash") or "bash")


def _extract_function(source: str, name: str) -> str:
    """Extract a top-level or indented bash function definition by brace depth."""
    pattern = re.compile(rf"^[ \t]*{re.escape(name)}\(\)\s*\{{", re.MULTILINE)
    match = pattern.search(source)
    if not match:
        raise AssertionError(f"could not locate function {name}() in {VALIDATOR}")
    lines = source[match.start() :].splitlines(keepends=True)
    collected: list[str] = []
    depth = 0
    for line in lines:
        collected.append(line)
        # Strip comments after whitespace when counting braces for simple functions.
        code = re.sub(r"(^|\s)#.*$", "", line)
        depth += code.count("{") - code.count("}")
        if depth == 0:
            break
    if depth != 0:
        raise AssertionError(f"unbalanced braces while extracting {name}()")
    return "".join(collected)


def _extract_signal_trap(source: str, sig: str) -> str:
    """Extract the top-level INT or TERM trap statement verbatim from validate-groundwork."""
    pattern = re.compile(
        rf"^trap 'if \[\[ \"\$validation_terminating\" -eq 0 \]\]; then\n.*?^fi' {re.escape(sig)}$",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(source)
    if not match:
        raise AssertionError(f"could not locate top-level {sig} trap in {VALIDATOR}")
    return match.group(0)


def _tmux_server_alive(socket: str) -> bool:
    proc = subprocess.run(
        ["tmux", "-L", socket, "list-sessions"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if proc.returncode == 0:
        return True
    ps = subprocess.run(
        ["ps", "-axo", "pid=,ppid=,command="],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    for line in ps.stdout.splitlines():
        if f"-L {socket}" in line or f"-L{socket}" in line:
            return True
    return False


def _kill_socket(socket: str) -> None:
    subprocess.run(
        ["tmux", "-L", socket, "kill-server"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )


class ValidateTmuxCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = VALIDATOR.read_text(encoding="utf-8")
        self.tmp = tempfile.TemporaryDirectory(prefix="gw-tmux-cleanup-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.created_sockets: list[str] = []
        self.addCleanup(self._cleanup_any_stray_sockets)

    def _cleanup_any_stray_sockets(self) -> None:
        for sock in self.created_sockets:
            _kill_socket(sock)

    def test_every_tmux_new_session_registers_its_socket(self) -> None:
        lines = self.source.splitlines()
        new_session_lines = [
            idx
            for idx, line in enumerate(lines)
            if "tmux -L" in line and "new-session" in line
        ]
        self.assertGreaterEqual(len(new_session_lines), 8)
        for idx in new_session_lines:
            window = "\n".join(lines[max(0, idx - 5) : idx])
            self.assertIn(
                "register_validation_tmux_socket",
                window,
                f"scripts/validate-groundwork:{idx + 1} starts a tmux server without registering its socket",
            )

    def test_validator_wires_exit_int_term_tmux_cleanup(self) -> None:
        report_fn = _extract_function(self.source, "report_and_cleanup")
        cleanup_idx = report_fn.find("cleanup_validation_tmux_sockets")
        rm_idx = report_fn.find('rm -rf "$out_dir"')
        self.assertNotEqual(cleanup_idx, -1, "report_and_cleanup must call cleanup_validation_tmux_sockets")
        self.assertNotEqual(rm_idx, -1, "report_and_cleanup must remove out_dir")
        self.assertLess(
            cleanup_idx,
            rm_idx,
            "cleanup_validation_tmux_sockets must run before out_dir (holding the socket list) is removed",
        )
        self.assertIn("trap 'report_and_cleanup", self.source)
        self.assertIn("fi' INT", self.source)
        self.assertIn("fi' TERM", self.source)

    def _write_gcm_harness(self, *, fail_pipe_pane: bool = False) -> Path:
        reg_fn = _extract_function(self.source, "register_validation_tmux_socket")
        clean_fn = _extract_function(self.source, "cleanup_validation_tmux_sockets")
        main_fn = _extract_function(self.source, "run_gc_main_session")
        focus_fn = _extract_function(self.source, "run_gc_focus_session")
        int_trap = _extract_signal_trap(self.source, "INT")
        term_trap = _extract_signal_trap(self.source, "TERM")

        # Dummy groundwork-configure script that stays alive long enough to interrupt.
        fake_gc = self.root / "fake-gc"
        fake_gc.write_text("#!/usr/bin/env bash\nsleep 30\n", encoding="utf-8")
        fake_gc.chmod(0o755)

        stub_bin = self.root / "stub-bin"
        stub_bin.mkdir(exist_ok=True)
        path_prefix = ""
        if fail_pipe_pane:
            real_tmux = shutil.which("tmux")
            assert real_tmux is not None
            tmux_wrapper = stub_bin / "tmux"
            tmux_wrapper.write_text(
                f"#!/usr/bin/env bash\n"
                f'for arg in "$@"; do\n'
                f'  if [[ "$arg" == "pipe-pane" ]]; then exit 17; fi\n'
                f"done\n"
                f'exec "{real_tmux}" "$@"\n',
                encoding="utf-8",
            )
            tmux_wrapper.chmod(0o755)
            path_prefix = f'export PATH="{stub_bin}:$PATH"\n'

        harness = self.root / f"harness-{'pipe' if fail_pipe_pane else 'live'}.sh"
        harness.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f"{path_prefix}"
            'mode="$1"\n'
            'work="$2"\n'
            'validation_tmux_sockets_file="$work/tmux-sockets"\n'
            ': >"$validation_tmux_sockets_file"\n'
            'current_check="gcm-fixture"\n'
            'fail_reason=""\n'
            'gc_focus="$work/focus"\n'
            'mkdir -p "$gc_focus/bin" "$work/case/home" "$work/case/xdg"\n'
            'gc_focus_real_chezmoi="/usr/bin/true"\n'
            f'gc_bash="{BASH}"\n'
            f'gc_bin="{fake_gc.relative_to(self.root)}"\n'
            f'cd "{self.root}"\n'
            f"{reg_fn}\n"
            f"{clean_fn}\n"
            "validation_terminating=0\n"
            "existing_exit_trap() {\n"
            "  local status=$?\n"
            "  validation_terminating=1\n"
            "  trap '' INT TERM\n"
            "  cleanup_validation_tmux_sockets\n"
            '  printf "exit_ran:%s\\n" "$status" >"$work/exit-marker"\n'
            '  exit "$status"\n'
            "}\n"
            "trap 'existing_exit_trap' EXIT\n"
            f"{int_trap}\n"
            f"{term_trap}\n"
            f"{focus_fn}\n"
            f"{main_fn}\n"
            'sock="$(run_gc_main_session "$work/case")"\n'
            'printf "%s\\n" "$sock" >"$work/socket-name"\n'
            'case "$mode" in\n'
            "  fail)\n"
            "    false\n"
            "    ;;\n"
            "  wait)\n"
            '    : >"$work/ready"\n'
            "    while :; do sleep 0.1; done\n"
            "    ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        harness.chmod(0o755)
        return harness

    def _start_sentinel_tmux(self, label: str) -> str:
        sentinel = f"groundwork-sentinel-{label}-{os.getpid()}-{time.monotonic_ns()}"
        self.created_sockets.append(sentinel)
        proc = subprocess.run(
            ["tmux", "-L", sentinel, "-f", "/dev/null", "new-session", "-d", "sleep 60"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"failed to start sentinel tmux: {proc.stderr}")
        self.assertTrue(_tmux_server_alive(sentinel), "sentinel tmux server never started")
        return sentinel

    def _wait_for_file(self, path: Path, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if path.exists():
                return
            time.sleep(0.05)
        self.fail(f"timed out waiting for {path}")

    def _wait_for_socket_gone(self, socket: str, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not _tmux_server_alive(socket):
                return
            time.sleep(0.05)
        self.fail(f"tmux server for socket {socket} survived cleanup")

    def _assert_signal_cleans_gcm_tmux(self, sig: signal.Signals, expected_rc: int) -> None:
        if not shutil.which("tmux"):
            self.skipTest("tmux not installed")
        sentinel = self._start_sentinel_tmux(sig.name.lower())
        harness = self._write_gcm_harness()
        work = self.root / f"work-{sig.name.lower()}"
        work.mkdir()
        proc = subprocess.Popen(
            [BASH, str(harness), "wait", str(work)],
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self._wait_for_file(work / "ready")
            socket = (work / "socket-name").read_text(encoding="utf-8").strip()
            self.created_sockets.append(socket)
            self.assertRegex(socket, r"^groundwork-gcm-\d+-\d+$")
            self.assertTrue(_tmux_server_alive(socket), "fixture tmux server never started")
            os.killpg(proc.pid, sig)
            stdout, stderr = proc.communicate(timeout=10)
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
        self.assertEqual(proc.returncode, expected_rc, f"stdout={stdout!r} stderr={stderr!r}")
        self.assertTrue((work / "exit-marker").is_file(), "existing EXIT trap was clobbered")
        self.assertEqual((work / "exit-marker").read_text(encoding="utf-8").strip(), f"exit_ran:{expected_rc}")
        self._wait_for_socket_gone(socket)
        self.assertTrue(_tmux_server_alive(sentinel), "cleanup killed an unrelated sentinel tmux server")

    def test_sigint_cleans_gcm_tmux_server_and_preserves_exit_trap(self) -> None:
        self._assert_signal_cleans_gcm_tmux(signal.SIGINT, 130)

    def test_sigterm_cleans_gcm_tmux_server_and_preserves_exit_trap(self) -> None:
        self._assert_signal_cleans_gcm_tmux(signal.SIGTERM, 143)

    def test_early_failure_cleans_gcm_tmux_server(self) -> None:
        if not shutil.which("tmux"):
            self.skipTest("tmux not installed")
        sentinel = self._start_sentinel_tmux("fail")
        harness = self._write_gcm_harness()
        work = self.root / "work-fail"
        work.mkdir()
        proc = subprocess.run(
            [BASH, str(harness), "fail", str(work)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        socket = (work / "socket-name").read_text(encoding="utf-8").strip()
        self.created_sockets.append(socket)
        self.assertRegex(socket, r"^groundwork-gcm-\d+-\d+$")
        self.assertTrue((work / "exit-marker").is_file(), "existing EXIT trap did not run on failure")
        self._wait_for_socket_gone(socket)
        self.assertTrue(_tmux_server_alive(sentinel), "cleanup killed an unrelated sentinel tmux server")

    def test_subshell_pipe_pane_failure_still_cleans_gcm_tmux_server(self) -> None:
        if not shutil.which("tmux"):
            self.skipTest("tmux not installed")
        sentinel = self._start_sentinel_tmux("pipe-fail")
        harness = self._write_gcm_harness(fail_pipe_pane=True)
        work = self.root / "work-pipe-fail"
        work.mkdir()
        # Capture the socket name recorded before pipe-pane failed by copying the registry file
        # inside cleanup? Instead inspect by adding a small tee? Even simpler: inspect the
        # socket name from tmux list before exit? No — verify the registry file is emptied AND
        # check that no groundwork-gcm-* server belonging to this harness PID survives.
        proc = subprocess.run(
            [BASH, str(harness), "wait", str(work)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 17, proc.stderr)
        self.assertTrue((work / "exit-marker").is_file(), "existing EXIT trap did not run on subshell failure")
        # Confirm no tmux server exists for any groundwork-gcm socket created by this harness.
        self.assertEqual((work / "tmux-sockets").read_text(encoding="utf-8"), "")
        ps = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,command="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        # No tmux server with socket referencing the harness's work dir survives.
        for line in ps.stdout.splitlines():
            if "tmux" in line and "groundwork-gcm-" in line:
                # Extract socket name and check if its session references our temp dir.
                m = re.search(r"-L\s+(groundwork-gcm-\S+)", line)
                if m:
                    sock = m.group(1)
                    pane_cmd = subprocess.run(
                        ["tmux", "-L", sock, "list-panes", "-a", "-F", "#{pane_start_command}"],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    ).stdout
                    self.assertNotIn(str(work), pane_cmd, f"orphaned tmux server {sock} survived subshell failure")
        self.assertTrue(_tmux_server_alive(sentinel), "cleanup killed an unrelated sentinel tmux server")


if __name__ == "__main__":
    unittest.main()

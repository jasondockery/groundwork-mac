#!/usr/bin/env python3
"""Read-only dual-install detection for standalone ~/.local/bin/t3 vs Homebrew bin/t3."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LIB = REPO / "home/dot_local/share/groundwork/lib/coding-cli-ownership.sh"
DOCTOR = REPO / "home/dot_local/bin/executable_groundwork-doctor"
UPDATE_RUN = REPO / "home/dot_local/bin/executable_groundwork-update-run.tmpl"

STANDALONE_VERSION = "0.1.19-nightly.20261230.7045"
DESKTOP_VERSION = "0.1.19-nightly.20261228.6939"


class T3DualInstallTests(unittest.TestCase):
    """Temp HOME, fake Homebrew prefix, and fake t3 executables only."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="groundwork-t3-dual-install-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.bin = self.home / ".local/bin"
        self.bin.mkdir(parents=True)
        self.t3_home = self.home / ".t3"
        self.tools = self.root / "tools"
        self.tools.mkdir()
        self.prefix = self.root / "brew"
        (self.prefix / "bin").mkdir(parents=True)
        for name in ("dirname", "basename", "readlink", "cat", "sed", "tail", "uname", "ps"):
            found = shutil.which(name)
            self.assertIsNotNone(found, name)
            (self.tools / name).symlink_to(found)
        supervisor = shutil.which("timeout") or shutil.which("gtimeout")
        self.assertIsNotNone(supervisor, "coreutils timeout is a declared prerequisite")
        (self.tools / "timeout").symlink_to(supervisor)
        self.script(self.tools / "brew", 'printf "%s\\n" "$FAKE_BREW_PREFIX"')
        share = self.home / ".local/share/groundwork/lib"
        share.mkdir(parents=True)
        shutil.copy(LIB, share / LIB.name)
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.bin}:{self.tools}",
            "FAKE_BREW_PREFIX": str(self.prefix),
            "XDG_CONFIG_HOME": str(self.root / "xdg"),
        }

    def script(self, path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8")
        path.chmod(0o755)

    def fake_t3(self, target: Path, version_line: str) -> Path:
        self.script(target, f'printf "%s\\n" "{version_line}"')
        return target

    def install_standalone(self, version: str = STANDALONE_VERSION) -> Path:
        target = self.t3_home / "runtime" / version / "t3"
        self.fake_t3(target, f"t3 v{version}")
        link = self.bin / "t3"
        link.symlink_to(target)
        return link

    def report(self, extra_env=None):
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        command = ["/bin/bash", "-c", '. "$1"; gw_t3_dual_install_report', "test", str(LIB)]
        return subprocess.run(command, env=env, capture_output=True, text=True, timeout=15)

    def test_only_standalone_installed_is_silent(self):
        self.install_standalone()
        result = self.report()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_both_installed_with_desktop_path_symlink_warns_with_rm_hint_and_no_deletes(self):
        standalone = self.install_standalone(STANDALONE_VERSION)
        desktop_target = self.fake_t3(self.t3_home / "bin/t3", f"t3 v{DESKTOP_VERSION}")
        brew_t3 = self.prefix / "bin/t3"
        brew_t3.symlink_to(desktop_target)

        result = self.report()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"T3 Code warning: two t3 commands are installed: standalone {standalone} "
            f"(version {STANDALONE_VERSION}) and {brew_t3} "
            f"(version {DESKTOP_VERSION}, desktop PATH symlink to {self.t3_home}/bin/t3).",
            result.stdout,
        )
        self.assertIn(
            f"T3 Code chosen CLI owner: {standalone} "
            "(Groundwork standalone CLI installer; Homebrew t3-code@nightly manages only the desktop .app bundle).",
            result.stdout,
        )
        self.assertIn(f"Optional cleanup to keep a single t3 on PATH: rm {brew_t3}\n", result.stdout)
        self.assertNotIn("Inspect ", result.stdout)
        # Reporting is strictly read-only.
        self.assertTrue(standalone.is_symlink())
        self.assertTrue(brew_t3.is_symlink())
        self.assertTrue(desktop_target.exists())

    def test_dangling_desktop_symlink_reports_unknown_version_and_rm_hint(self):
        standalone = self.install_standalone(STANDALONE_VERSION)
        missing_target = self.t3_home / "bin/t3"
        brew_t3 = self.prefix / "bin/t3"
        brew_t3.symlink_to(missing_target)

        result = self.report()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"T3 Code warning: two t3 commands are installed: standalone {standalone} "
            f"(version {STANDALONE_VERSION}) and {brew_t3} "
            f"(version unknown, desktop PATH symlink to {self.t3_home}/bin/t3).",
            result.stdout,
        )
        self.assertIn(f"Optional cleanup to keep a single t3 on PATH: rm {brew_t3}\n", result.stdout)
        self.assertTrue(brew_t3.is_symlink())

    def test_non_desktop_file_at_brew_bin_gives_manual_inspect_hint_without_rm(self):
        standalone = self.install_standalone(STANDALONE_VERSION)
        brew_t3 = self.fake_t3(self.prefix / "bin/t3", f"t3 {DESKTOP_VERSION}")

        result = self.report()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"T3 Code warning: two t3 commands are installed: standalone {standalone} "
            f"(version {STANDALONE_VERSION}) and {brew_t3} (version {DESKTOP_VERSION}).",
            result.stdout,
        )
        self.assertIn(
            f"Inspect {brew_t3} before removing it manually; Groundwork never deletes it automatically.\n",
            result.stdout,
        )
        self.assertNotIn(f"rm {brew_t3}", result.stdout)
        self.assertTrue(brew_t3.exists())

    def test_symlink_to_same_resolved_target_is_silent(self):
        standalone = self.install_standalone(STANDALONE_VERSION)
        brew_t3 = self.prefix / "bin/t3"
        brew_t3.symlink_to(standalone)

        result = self.report()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_unparseable_or_escape_version_falls_back_to_unknown(self):
        self.install_standalone(STANDALONE_VERSION)
        brew_t3 = self.prefix / "bin/t3"
        self.script(brew_t3, r'printf "t3 \033[31m0.1.19\033[0m\n"')

        result = self.report()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"and {brew_t3} (version unknown).", result.stdout)
        self.assertNotIn("\x1b", result.stdout)

    def test_control_chars_in_env_or_prefix_are_rejected(self):
        standalone = self.install_standalone(STANDALONE_VERSION)
        brew_t3 = self.fake_t3(self.prefix / "bin/t3", f"t3 v{DESKTOP_VERSION}")

        # Control chars in T3CODE_INSTALL_BIN_DIR and T3CODE_HOME fall back to defaults.
        result = self.report(
            extra_env={
                "T3CODE_INSTALL_BIN_DIR": f"{self.bin}\x1b[31m",
                "T3CODE_HOME": f"{self.t3_home}\x1b[31m",
            }
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"standalone {standalone}", result.stdout)
        self.assertIn(f"and {brew_t3}", result.stdout)
        self.assertNotIn("\x1b", result.stdout)

        # Control chars in Homebrew prefix fail closed (silent, no escape emitted).
        result = self.report(extra_env={"FAKE_BREW_PREFIX": f"{self.prefix}\x1b[31m"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_wiring_in_update_run_and_doctor(self):
        update_src = UPDATE_RUN.read_text(encoding="utf-8")
        self.assertIn(
            '  gw_claude_ownership_report\n'
            '  gw_claude_dual_install_report {{ get . "claude_code_owner" | default "homebrew" | toString | quote }}\n'
            '  gw_t3_dual_install_report\n',
            update_src,
        )

        doctor_src = DOCTOR.read_text(encoding="utf-8")
        self.assertIn(
            '  gw_claude_ownership_report\n'
            '  gw_claude_dual_install_report "$owner"\n'
            '  gw_t3_dual_install_report\n',
            doctor_src,
        )

        # Live execution of groundwork-doctor --ai-tools reports the dual install without failing.
        self.install_standalone(STANDALONE_VERSION)
        desktop_target = self.fake_t3(self.t3_home / "bin/t3", f"t3 v{DESKTOP_VERSION}")
        brew_t3 = self.prefix / "bin/t3"
        brew_t3.symlink_to(desktop_target)
        result = subprocess.run(
            ["/bin/bash", str(DOCTOR), "--ai-tools"],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("== AI tools ==", result.stdout)
        self.assertIn("T3 Code warning: two t3 commands are installed:", result.stdout)
        self.assertIn(f"Optional cleanup to keep a single t3 on PATH: rm {brew_t3}", result.stdout)


if __name__ == "__main__":
    unittest.main()

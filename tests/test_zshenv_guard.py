#!/usr/bin/env python3
"""Behavior tests for home/modify_dot_zshenv.

Verifies non-destructive ~/.zshenv management against temporary directories and
real zsh/sh/bash/chezmoi invocations. Never touches the real HOME.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MODIFY_ZSHENV = REPO / "home/modify_dot_zshenv"

START_MARKER = "# >>> groundwork local-bin PATH >>>"
END_MARKER = "# <<< groundwork local-bin PATH <<<"

PRO_ZSHENV = """\
# ~/.zshenv — sourced by ALL zsh invocations (interactive, non-interactive,
# login, non-login). Keep this minimal; only PATH and critical env vars.

# Homebrew (Apple Silicon)
if [ -d /opt/homebrew/bin ]; then
  export PATH="/opt/homebrew/bin:$PATH"
fi
"""


class ZshenvGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="groundwork-zshenv-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def run_modify(self, stdin_text: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(MODIFY_ZSHENV)],
            input=stdin_text,
            text=True,
            capture_output=True,
            timeout=15,
        )

    def test_modify_script_is_executable(self) -> None:
        self.assertTrue(MODIFY_ZSHENV.is_file())
        self.assertTrue(os.access(MODIFY_ZSHENV, os.X_OK))

    def test_pro_existing_content_preserved_and_local_bin_wins_in_zsh_c(self) -> None:
        res = self.run_modify(PRO_ZSHENV)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.stdout
        self.assertTrue(out.startswith(PRO_ZSHENV + "\n"))
        self.assertEqual(out.count(START_MARKER), 1)
        self.assertEqual(out.count(END_MARKER), 1)

        if not shutil.which("zsh"):
            self.skipTest("zsh is not installed")

        home = self.root / "pro-home"
        local_bin = home / ".local/bin"
        brew_bin = self.root / "fake-homebrew/bin"
        local_bin.mkdir(parents=True)
        brew_bin.mkdir(parents=True)
        (local_bin / "gh").write_text("#!/bin/sh\necho local-wrapper\n")
        (local_bin / "gh").chmod(0o755)
        (brew_bin / "gh").write_text("#!/bin/sh\necho brew-gh\n")
        (brew_bin / "gh").chmod(0o755)

        pro_with_fake_brew = PRO_ZSHENV.replace("/opt/homebrew/bin", str(brew_bin))
        guarded = self.run_modify(pro_with_fake_brew)
        self.assertEqual(guarded.returncode, 0, guarded.stderr)
        (home / ".zshenv").write_text(guarded.stdout)

        # Simulate a parent environment where ~/.local/bin was already on PATH,
        # then ~/.zshenv prepends brew_bin, then the Groundwork block restores
        # ~/.local/bin to the front without duplicating it.
        env = {
            "HOME": str(home),
            "PATH": f"{local_bin}:{brew_bin}:/usr/bin:/bin",
        }
        which_gh = subprocess.run(
            ["zsh", "-c", "command -v gh"],
            env=env,
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(which_gh.returncode, 0, which_gh.stderr)
        self.assertEqual(which_gh.stdout.strip(), str(local_bin / "gh"))

        path_out = subprocess.run(
            ["zsh", "-c", 'printf "%s" "$PATH"'],
            env=env,
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(path_out.returncode, 0, path_out.stderr)
        entries = path_out.stdout.split(":")
        self.assertEqual(entries[0], str(local_bin))
        self.assertEqual(entries.count(str(local_bin)), 1)
        self.assertIn(str(brew_bin), entries)

    def test_absent_file_creates_minimal_guard_and_preserves_air_behavior(self) -> None:
        res = self.run_modify("")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.startswith(START_MARKER + "\n"))
        self.assertTrue(res.stdout.endswith(END_MARKER + "\n"))

        if not shutil.which("zsh"):
            self.skipTest("zsh is not installed")

        home = self.root / "air-home"
        home.mkdir()
        (home / ".zshenv").write_text(res.stdout)

        # When ~/.local/bin does not exist yet, PATH is untouched.
        base_path = "/opt/homebrew/bin:/usr/bin:/bin"
        no_dir = subprocess.run(
            ["zsh", "-c", 'printf "%s" "$PATH"'],
            env={"HOME": str(home), "PATH": base_path},
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(no_dir.returncode, 0, no_dir.stderr)
        self.assertEqual(no_dir.stdout, base_path)

        # When ~/.local/bin exists and is already first (Air's normal case), PATH is untouched.
        local_bin = home / ".local/bin"
        local_bin.mkdir(parents=True)
        air_path = f"{local_bin}:/opt/homebrew/bin:/usr/bin:/bin"
        air_same = subprocess.run(
            ["zsh", "-c", 'printf "%s" "$PATH"'],
            env={"HOME": str(home), "PATH": air_path},
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(air_same.returncode, 0, air_same.stderr)
        self.assertEqual(air_same.stdout, air_path)

        # When ~/.local/bin exists and is absent from PATH (e.g., clean launchd zsh -c),
        # it is prepended ahead of Homebrew.
        prepended = subprocess.run(
            ["zsh", "-c", 'printf "%s" "$PATH"'],
            env={"HOME": str(home), "PATH": base_path},
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(prepended.returncode, 0, prepended.stderr)
        self.assertEqual(prepended.stdout, f"{local_bin}:{base_path}")

    def test_user_lines_before_and_after_preserved_and_stale_block_updated(self) -> None:
        existing = (
            "# user header\n"
            "export FOO=before\n"
            "\n"
            f"{START_MARKER}\n"
            'export PATH="$HOME/.local/bin:$PATH" # stale body\n'
            f"{END_MARKER}\n"
            "\n"
            "# user footer\n"
            "export BAR=after\n"
        )
        res = self.run_modify(existing)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.stdout
        self.assertIn("# user header\nexport FOO=before\n", out)
        self.assertIn("# user footer\nexport BAR=after\n", out)
        self.assertNotIn("stale body", out)
        self.assertLess(out.index("export FOO=before"), out.index(START_MARKER))
        self.assertLess(out.index(END_MARKER), out.index("export BAR=after"))
        self.assertEqual(out.count(START_MARKER), 1)
        self.assertEqual(out.count(END_MARKER), 1)

    def test_already_guarded_and_repeated_apply_are_idempotent(self) -> None:
        first = self.run_modify(PRO_ZSHENV)
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_modify(first.stdout)
        self.assertEqual(second.returncode, 0, second.stderr)
        third = self.run_modify(second.stdout)
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(second.stdout, third.stdout)

        # Duplicate Groundwork blocks are collapsed to a single canonical block.
        duplicated = first.stdout + "\n" + self.run_modify("").stdout
        collapsed = self.run_modify(duplicated)
        self.assertEqual(collapsed.returncode, 0, collapsed.stderr)
        self.assertEqual(collapsed.stdout.count(START_MARKER), 1)
        self.assertEqual(collapsed.stdout.count(END_MARKER), 1)

    def test_malformed_markers_fail_closed(self) -> None:
        cases = [
            ("unclosed", f"export FOO=1\n{START_MARKER}\nexport PATH=\"$HOME/.local/bin:$PATH\"\n"),
            ("nested", f"{START_MARKER}\n{START_MARKER}\n{END_MARKER}\n"),
            ("unmatched_end", f"export FOO=1\n{END_MARKER}\n"),
        ]
        for name, content in cases:
            with self.subTest(name=name):
                res = self.run_modify(content)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("preserved", res.stderr)

    def test_posix_sh_bash_and_zsh_compatibility_with_spaces_and_duplicates(self) -> None:
        block = self.run_modify("").stdout
        zshenv_file = self.root / "syntax.zshenv"
        zshenv_file.write_text(block)

        for shell in ("sh", "bash", "zsh"):
            if not shutil.which(shell):
                continue
            with self.subTest(syntax=shell):
                chk = subprocess.run([shell, "-n", str(zshenv_file)], capture_output=True, text=True, timeout=15)
                self.assertEqual(chk.returncode, 0, chk.stderr)

        spaced_home = self.root / "user home"
        local_bin = spaced_home / ".local/bin"
        local_bin.mkdir(parents=True)

        for shell in ("sh", "bash", "zsh"):
            shell_path = shutil.which(shell)
            if not shell_path:
                continue
            with self.subTest(runtime=shell):
                dup_path = f"/opt/homebrew/bin:{local_bin}:{local_bin}:/usr/bin:{local_bin}:/bin"
                res = subprocess.run(
                    [shell_path, "-c", f'. "{zshenv_file}"; printf "%s" "$PATH"'],
                    env={"HOME": str(spaced_home), "PATH": dup_path},
                    text=True,
                    capture_output=True,
                    timeout=15,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout, f"{local_bin}:/opt/homebrew/bin:/usr/bin:/bin")

                # Clear PATH inside the shell: Linux zsh replaces an empty
                # inherited PATH with its default path before ~/.zshenv runs.
                empty_res = subprocess.run(
                    [shell_path, "-c", f'PATH=; . "{zshenv_file}"; printf "%s" "$PATH"'],
                    env={"HOME": str(spaced_home), "PATH": ""},
                    text=True,
                    capture_output=True,
                    timeout=15,
                )
                self.assertEqual(empty_res.returncode, 0, empty_res.stderr)
                self.assertEqual(empty_res.stdout, str(local_bin))

    def test_real_chezmoi_apply_against_temp_home(self) -> None:
        if not shutil.which("chezmoi"):
            self.skipTest("chezmoi is not installed")

        src = self.root / "chezmoi-src"
        src.mkdir()
        shutil.copy2(MODIFY_ZSHENV, src / "modify_dot_zshenv")
        cfg = self.root / "chezmoi.toml"
        cfg.write_text("")
        state = self.root / "chezmoi-state.boltdb"
        cache = self.root / "chezmoi-cache"

        for case, initial in (("absent", None), ("pro", PRO_ZSHENV)):
            with self.subTest(case=case):
                dest = self.root / f"dest-{case}"
                dest.mkdir()
                target = dest / ".zshenv"
                if initial is not None:
                    target.write_text(initial)

                cmd_base = [
                    "chezmoi",
                    "--config",
                    str(cfg),
                    "--persistent-state",
                    str(state),
                    "--cache",
                    str(cache),
                    "--source",
                    str(src),
                    "--destination",
                    str(dest),
                ]
                apply1 = subprocess.run(
                    [*cmd_base, "apply", "--force"],
                    env={"HOME": str(dest), "PATH": os.environ["PATH"]},
                    text=True,
                    capture_output=True,
                    timeout=30,
                )
                self.assertEqual(apply1.returncode, 0, apply1.stderr)
                self.assertTrue(target.is_file())
                after1 = target.read_text()
                self.assertEqual(after1.count(START_MARKER), 1)
                self.assertEqual(after1.count(END_MARKER), 1)
                if initial is not None:
                    self.assertTrue(after1.startswith(initial + "\n"))

                # Second apply is a no-op and diff is empty.
                diff = subprocess.run(
                    [*cmd_base, "diff"],
                    env={"HOME": str(dest), "PATH": os.environ["PATH"]},
                    text=True,
                    capture_output=True,
                    timeout=30,
                )
                self.assertEqual(diff.returncode, 0, diff.stderr)
                self.assertEqual(diff.stdout, "")

                apply2 = subprocess.run(
                    [*cmd_base, "apply", "--force"],
                    env={"HOME": str(dest), "PATH": os.environ["PATH"]},
                    text=True,
                    capture_output=True,
                    timeout=30,
                )
                self.assertEqual(apply2.returncode, 0, apply2.stderr)
                self.assertEqual(target.read_text(), after1)


if __name__ == "__main__":
    unittest.main()

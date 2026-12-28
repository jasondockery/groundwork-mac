"""Tests for Rex installation, starter init.lua, Linux hook, and doctor checks."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BREWFILE = REPO / "home/dot_config/homebrew/Brewfile.tmpl"
REX_HOOK = REPO / "home/run_after_19-rex.sh.tmpl"
REX_INIT = REPO / "home/dot_config/rex/init.lua"
DOCTOR = REPO / "home/dot_local/bin/executable_groundwork-doctor"


def make_executable(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class RexTests(unittest.TestCase):
    def render_template(
        self,
        path: Path,
        *,
        os_name: str = "darwin",
        arch: str = "arm64",
        headless: bool = False,
    ) -> str:
        override = {
            "headless": headless,
            "name": "Test User",
            "email_personal": "test@example.com",
            "email_work": "",
            "code_dir": "~/code",
            "reset_existing_configs": False,
            "password_manager": "none",
            "signingkey": "",
            "obsidian_vault_name": "",
            "game_dev": False,
            "xcode": False,
            "beta": False,
            "chezmoi": {
                "os": os_name,
                "arch": arch,
                "sourceDir": str(REPO / "home"),
            },
        }
        result = subprocess.run(
            [
                "chezmoi",
                "--source",
                str(REPO),
                "execute-template",
                "--override-data",
                json.dumps(override),
            ],
            input=path.read_text(encoding="utf-8"),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"chezmoi execute-template failed for {path.name}: {result.stderr}",
        )
        return result.stdout

    def test_brewfile_includes_rex_app_only_on_desktop_macos(self) -> None:
        cases = [
            ("darwin", "arm64", False, True),
            ("darwin", "amd64", False, True),
            ("darwin", "arm64", True, False),
            ("linux", "arm64", False, False),
            ("linux", "amd64", True, False),
        ]
        for os_name, arch, headless, expect_cask in cases:
            with self.subTest(os=os_name, arch=arch, headless=headless):
                rendered = self.render_template(
                    BREWFILE, os_name=os_name, arch=arch, headless=headless
                )
                has_cask = 'cask "rex-app"' in rendered
                self.assertEqual(has_cask, expect_cask)
                # Never install the unrelated Perl `rex` formula.
                self.assertNotIn('brew "rex"', rendered)

    def test_managed_init_lua_and_local_override_support(self) -> None:
        self.assertTrue(REX_INIT.is_file())
        self.assertFalse((REPO / "home/dot_config/rex/create_init.lua").exists())
        content = REX_INIT.read_text(encoding="utf-8")
        self.assertIn("rex config reload", content)
        self.assertIn("core/docs/rex.md", content)
        self.assertIn("/rex/local.lua", content)

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            (home / ".config").mkdir(parents=True)
            config_toml = Path(tmp) / "chezmoi.toml"
            config_toml.write_text(
                '[data]\n  headless = false\n  terminal_multiplexer = "tmux"\n',
                encoding="utf-8",
            )
            config_path = home / ".config/rex/init.lua"
            local_override = home / ".config/rex/local.lua"
            env = dict(os.environ, HOME=str(home))

            # Apply creates the managed init.lua file.
            first = subprocess.run(
                [
                    "chezmoi",
                    "--config",
                    str(config_toml),
                    "--source",
                    str(REPO),
                    "--destination",
                    str(home),
                    "--no-tty",
                    "apply",
                    "--include",
                    "dirs,files",
                    str(home / ".config/rex"),
                ],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertTrue(config_path.is_file())
            self.assertEqual(config_path.read_text(encoding="utf-8"), content)

            # Machine-local overrides in local.lua survive chezmoi apply.
            custom = "-- machine-local override\n"
            local_override.write_text(custom, encoding="utf-8")
            second = subprocess.run(
                [
                    "chezmoi",
                    "--config",
                    str(config_toml),
                    "--source",
                    str(REPO),
                    "--destination",
                    str(home),
                    "--no-tty",
                    "apply",
                    "--include",
                    "dirs,files",
                    str(home / ".config/rex"),
                ],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(local_override.read_text(encoding="utf-8"), custom)

    def test_rex_hook_syntax_and_behavior(self) -> None:
        rendered = self.render_template(REX_HOOK, os_name="linux", arch="amd64", headless=True)
        syntax = subprocess.run(
            ["bash", "-n"],
            input=rendered,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hook_path = root / "run_after_19-rex.sh"
            make_executable(hook_path, rendered)

            # 1. macOS: exits 0 without touching curl.
            mac_home = root / "mac-home"
            mac_home.mkdir()
            mac_bin = root / "mac-bin"
            make_executable(mac_bin / "uname", "#!/usr/bin/env bash\necho Darwin\n")
            make_executable(mac_bin / "curl", "#!/usr/bin/env bash\nexit 99\n")
            mac_res = subprocess.run(
                [str(hook_path)],
                env={
                    "HOME": str(mac_home),
                    "PATH": f"{mac_bin}:/usr/bin:/bin",
                },
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(mac_res.returncode, 0, mac_res.stderr)

            # 2. Linux with system rex on PATH outside ~/.local/bin: exits 0 without curl.
            sys_home = root / "sys-home"
            sys_home.mkdir()
            sys_bin = root / "sys-bin"
            make_executable(sys_bin / "uname", "#!/usr/bin/env bash\necho Linux\n")
            make_executable(sys_bin / "rex", "#!/usr/bin/env bash\necho 'rex 1.0.0'\n")
            make_executable(sys_bin / "curl", "#!/usr/bin/env bash\nexit 99\n")
            sys_res = subprocess.run(
                [str(hook_path)],
                env={
                    "HOME": str(sys_home),
                    "PATH": f"{sys_home / '.local/bin'}:{sys_bin}:/usr/bin:/bin",
                },
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(sys_res.returncode, 0, sys_res.stderr)
            self.assertFalse((sys_home / ".local/bin/rex").exists())

            # 3. Linux with missing rex: downloads installer and runs `--user`.
            lin_home = root / "lin-home"
            lin_home.mkdir()
            lin_bin = root / "lin-bin"
            calls_log = root / "calls.log"
            make_executable(lin_bin / "uname", "#!/usr/bin/env bash\necho Linux\n")
            make_executable(
                lin_bin / "timeout",
                f"""#!/usr/bin/env bash
set -euo pipefail
printf 'timeout %s\\n' "$*" >>"{calls_log}"
shift 2
exec "$@"
""",
            )
            make_executable(
                lin_bin / "curl",
                f"""#!/usr/bin/env bash
set -euo pipefail
out=""
url=""
while (($#)); do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    https://*) url="$1"; shift ;;
    *) shift ;;
  esac
done
printf 'curl %s\\n' "$url" >>"{calls_log}"
cat <<'EOS' >"$out"
#!/bin/sh
printf 'installer %s\\n' "$*" >>"{calls_log}"
mkdir -p "$HOME/.local/bin"
cat <<'EOB' >"$HOME/.local/bin/rex"
#!/bin/sh
if [ "$1" != "version" ]; then
  echo "Error: unknown flag: $1" >&2
  exit 2
fi
echo "rex 1.0.1"
EOB
chmod +x "$HOME/.local/bin/rex"
EOS
""",
            )
            lin_env = {
                "HOME": str(lin_home),
                "PATH": f"{lin_home / '.local/bin'}:{lin_bin}:/usr/bin:/bin",
            }
            install_res = subprocess.run(
                [str(hook_path)],
                env=lin_env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(install_res.returncode, 0, install_res.stderr)
            self.assertTrue((lin_home / ".local/bin/rex").is_file())
            log_text = calls_log.read_text(encoding="utf-8")
            self.assertIn("curl https://pkgs.superlogical.com/rex/install.sh", log_text)
            self.assertIn("timeout --kill-after=5s 300 sh ", log_text)
            self.assertIn("installer --user", log_text)
            self.assertIn(f"timeout --kill-after=5s 15 {lin_home / '.local/bin/rex'} version", log_text)

            # 4. Subsequent normal apply is a no-op.
            calls_log.write_text("", encoding="utf-8")
            noop_res = subprocess.run(
                [str(hook_path)],
                env=lin_env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(noop_res.returncode, 0, noop_res.stderr)
            self.assertEqual(calls_log.read_text(encoding="utf-8"), "")

            # 5. Maintenance apply updates ~/.local/bin/rex via --user.
            maint_env = dict(lin_env, GROUNDWORK_UPDATE_SCOPE="maintenance")
            maint_res = subprocess.run(
                [str(hook_path)],
                env=maint_env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(maint_res.returncode, 0, maint_res.stderr)
            self.assertIn("installer --user", calls_log.read_text(encoding="utf-8"))

            # 6. Non-executable ~/.local/bin/rex fails explicitly.
            (lin_home / ".local/bin/rex").chmod(0o644)
            bad_res = subprocess.run(
                [str(hook_path)],
                env=lin_env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(bad_res.returncode, 0)
            self.assertIn("Preserving unusable", bad_res.stderr)

            # 7. Linux without GNU timeout on PATH fails explicitly before curl.
            no_timeout_home = root / "no-timeout-home"
            no_timeout_home.mkdir()
            no_timeout_bin = root / "no-timeout-bin"
            make_executable(no_timeout_bin / "uname", "#!/bin/bash\necho Linux\n")
            make_executable(no_timeout_bin / "curl", "#!/bin/bash\nexit 99\n")
            no_timeout_res = subprocess.run(
                ["/bin/bash", str(hook_path)],
                env={
                    "HOME": str(no_timeout_home),
                    "PATH": f"{no_timeout_home / '.local/bin'}:{no_timeout_bin}",
                },
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(no_timeout_res.returncode, 0)
            self.assertIn("GNU timeout is required for the Rex installer.", no_timeout_res.stderr)

    def test_doctor_rex_section_is_read_only_and_accurate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            fake_bin = root / "bin"
            make_executable(
                fake_bin / "rex",
                "#!/usr/bin/env bash\n[[ \"${1:-}\" == version ]] || exit 2\necho 'rex 1.0.1'\n",
            )
            config = home / ".config/rex/init.lua"
            config.parent.mkdir(parents=True)
            config.write_text("-- test\n", encoding="utf-8")
            fake_app = root / "Rex.app"
            fake_app.mkdir()

            mac_res = subprocess.run(
                [str(DOCTOR), "--rex"],
                env={
                    "HOME": str(home),
                    "PATH": f"{fake_bin}:/usr/bin:/bin",
                    "GROUNDWORK_DOCTOR_OS": "Darwin",
                    "GROUNDWORK_DOCTOR_REX_APP": str(fake_app),
                },
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(mac_res.returncode, 0, mac_res.stderr)
            self.assertIn("== Rex ==", mac_res.stdout)
            self.assertIn("rex 1.0.1", mac_res.stdout)
            self.assertIn(str(config), mac_res.stdout)
            self.assertIn(f"desktop app: {fake_app}", mac_res.stdout)

            linux_res = subprocess.run(
                [str(DOCTOR), "--rex"],
                env={
                    "HOME": str(home),
                    "PATH": f"{fake_bin}:/usr/bin:/bin",
                    "GROUNDWORK_DOCTOR_OS": "Linux",
                },
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(linux_res.returncode, 0, linux_res.stderr)
            self.assertIn("== Rex ==", linux_res.stdout)
            self.assertIn("rex 1.0.1", linux_res.stdout)


if __name__ == "__main__":
    unittest.main()

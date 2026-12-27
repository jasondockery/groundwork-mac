#!/usr/bin/env python3
"""Behavior tests for groundwork-mac's adoption of groundwork-core git-credential/.

Runs real git, the real Groundwork installer/doctor wrappers, and the pinned
core/git-credential scripts against a temporary HOME, temporary system/global
git config, and a fake gh on PATH. Never touches the real HOME or the network.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE_CRED = REPO / "core/git-credential"
INSTALL = REPO / "home/dot_local/share/groundwork/lib/github-https-install.sh"
DOCTOR = REPO / "home/dot_local/bin/executable_groundwork-doctor"
MODIFY_ZSHENV = REPO / "home/modify_dot_zshenv"
GITCONFIG_TMPL = REPO / "home/dot_gitconfig.tmpl"
RUN_AFTER_TMPL = REPO / "home/run_after_25-github-https-credentials.sh.tmpl"
DEAD_PROXY = "http://127.0.0.1:9"

FAKE_GH = r"""#!/bin/sh
case "$1 $2" in
  "auth token")
    u=; while [ $# -gt 0 ]; do
      case "$1" in
        -u|--user) u=$2; shift 2 ;;
        --user=*) u=${1#--user=}; shift ;;
        *) shift ;;
      esac
    done
    case " $FAKE_GH_ACCOUNTS " in *" $u "*) echo "tok-$u" ;; *) exit 1 ;; esac ;;
  "auth status")
    printf 'GH_TOKEN=%s\n' "${GH_TOKEN:-}"
    for a in $FAKE_GH_ACCOUNTS; do echo "  ✓ Logged in to github.com account $a (keyring)"; done ;;
  "auth git-credential")
    [ "$3" = get ] || exit 0
    cat >/dev/null
    set -- $FAKE_GH_ACCOUNTS
    [ -n "${1:-}" ] || exit 0
    printf 'username=%s\npassword=tok-%s\n' "$1" "$1" ;;
  "config get")
    [ "$3" = git_protocol ] && [ -f "$FAKE_GH_STATE/proto" ] && cat "$FAKE_GH_STATE/proto" || exit 1 ;;
  "config set")
    shift 2
    echo "$2" > "$FAKE_GH_STATE/proto" ;;
  "pr list")
    printf 'GH_TOKEN=%s GITHUB_TOKEN=%s\n' "${GH_TOKEN:-}" "${GITHUB_TOKEN:-}" ;;
  *) exit 2 ;;
esac
"""


class GitHubHttpsCredentialsTests(unittest.TestCase):
    def setUp(self) -> None:
        if not (CORE_CRED / "setup-github-https.sh").exists():
            if os.environ.get("CI"):
                self.fail("core submodule is not checked out")
            self.skipTest("core submodule is not checked out")
        self.tmp = tempfile.TemporaryDirectory(prefix="groundwork-github-https-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.gh = self.bin_dir / "gh"
        self.gh.write_text(FAKE_GH)
        self.gh.chmod(0o755)
        self.sysconfig = self.root / "sysconfig"
        self.sysconfig.write_text("")
        self.gitconfig = self.home / ".gitconfig"
        self.owned = self.home / ".config/groundwork/github-https.gitconfig"
        self.accounts_file = self.home / ".config/groundwork/github-https-accounts.conf"
        self.local_bin = self.home / ".local/bin"
        self.gh_wrapper = self.local_bin / "gh"
        self.code_dir = self.home / "code"
        self.code_dir.mkdir()
        self.env = {
            "PATH": f"{self.local_bin}:{self.bin_dir}:{os.environ['PATH']}",
            "HOME": str(self.home),
            "TMPDIR": str(self.root),
            "GIT_CONFIG_SYSTEM": str(self.sysconfig),
            "GIT_CONFIG_PARAMETERS": f"'http.proxy={DEAD_PROXY}' 'https.proxy={DEAD_PROXY}'",
            "HTTPS_PROXY": DEAD_PROXY,
            "HTTP_PROXY": DEAD_PROXY,
            "ALL_PROXY": DEAD_PROXY,
            "NO_PROXY": "",
            "GIT_TERMINAL_PROMPT": "0",
            "GROUNDWORK_CORE_DIR": str(REPO / "core"),
            "GROUNDWORK_CODE_DIR": str(self.code_dir),
            "GROUNDWORK_GH_TRUSTED_PATHS": "",
            "FAKE_GH_STATE": str(self.root),
            "FAKE_GH_ACCOUNTS": "jasondockery work-account",
        }
        self._render_gitconfig()

    def _render_gitconfig(self) -> None:
        config_dir = self.root / "chezmoi-config"
        config_dir.mkdir(exist_ok=True)
        config_path = config_dir / "chezmoi.toml"
        config_path.write_text(
            '[data]\n'
            'name = "Test User"\n'
            'email_personal = "personal@example.com"\n'
            'email_work = "work@example.com"\n'
            'code_dir = "~/code"\n'
            'password_manager = "none"\n'
            'signingkey = ""\n'
            'git_identity = "personal"\n'
        )
        res = subprocess.run(
            [
                "chezmoi",
                "--config",
                str(config_path),
                "--source",
                str(REPO / "home"),
                "execute-template",
                "--file",
                str(GITCONFIG_TMPL),
            ],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.gitconfig.write_text(res.stdout)

    def run_cmd(self, *cmd: str, env: dict[str, str] | None = None, input_text: str | None = None,
                cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(cmd),
            env=env or self.env,
            input=input_text,
            cwd=cwd or self.home,
            text=True,
            capture_output=True,
            timeout=30,
        )

    def fill(self, path: str, env: dict[str, str] | None = None, rc: int = 0) -> dict[str, str]:
        res = self.run_cmd(
            "git",
            "credential",
            "fill",
            env=env,
            input_text=f"protocol=https\nhost=github.com\npath={path}\n\n",
        )
        self.assertEqual(res.returncode, rc, res.stderr)
        return dict(line.split("=", 1) for line in res.stdout.splitlines() if "=" in line)

    def test_rendered_gitconfig_has_include_no_insteadof_and_works_when_owned_missing(self) -> None:
        text = self.gitconfig.read_text()
        self.assertIn("path = ~/.config/groundwork/github-https.gitconfig", text)
        self.assertLess(
            text.index('[credential "https://github.com"]'),
            text.index("path = ~/.config/groundwork/github-https.gitconfig"),
        )
        self.assertLess(
            text.index("path = ~/.config/groundwork/github-https.gitconfig"),
            text.index("path = ~/.gitconfig.local"),
        )
        self.assertNotIn("insteadOf", text)
        self.assertNotIn("pushInsteadOf", text)
        self.assertFalse(self.owned.exists())

        # Missing owned file does not break git; fallback gh helper still serves active account.
        got = self.fill("jasondockery/groundwork-mac.git")
        self.assertEqual((got["username"], got["password"]), ("jasondockery", "tok-jasondockery"))

    def test_install_routes_default_and_override_accounts_and_is_idempotent(self) -> None:
        self.accounts_file.parent.mkdir(parents=True, exist_ok=True)
        self.accounts_file.write_text(
            "# Work Mac extra mapping (differs from personal default)\n"
            "work-org = work-account\n"
        )
        res = self.run_cmd("bash", str(INSTALL), "--core-dir", str(CORE_CRED))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(self.owned.exists())
        owned_text = self.owned.read_text()
        self.assertNotIn("insteadOf", owned_text)
        self.assertNotIn("pushInsteadOf", owned_text)
        # Wrapper is installed into ~/.local/bin/gh while github-https.gitconfig
        # still records the real gh binary (never the wrapper).
        self.assertTrue(self.gh_wrapper.exists())
        self.assertTrue(os.access(self.gh_wrapper, os.X_OK))
        self.assertIn("# groundwork-gh-owner-wrapper", self.gh_wrapper.read_text()[:128])
        self.assertIn(f"!{self.gh} auth git-credential", owned_text)
        self.assertNotIn(f"!{self.gh_wrapper} auth git-credential", owned_text)

        # Personal owner -> jasondockery; work org -> work-account; unmapped -> active (jasondockery).
        self.assertEqual(self.fill("jasondockery/groundwork-mac.git")["username"], "jasondockery")
        self.assertEqual(self.fill("work-org/internal-app.git")["username"], "work-account")
        self.assertEqual(self.fill("someone-else/repo.git")["username"], "jasondockery")

        # Second run changes nothing and stays quiet (even with wrapper first on PATH).
        res2 = self.run_cmd("bash", str(INSTALL), "--core-dir", str(CORE_CRED))
        self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
        self.assertEqual(res2.stdout.strip(), "")

        # Doctor passes outside and inside repos under GROUNDWORK_CODE_DIR, with no token leakage.
        repo = self.code_dir / "internal-app"
        self.run_cmd("git", "init", "-q", str(repo))
        self.run_cmd("git", "-C", str(repo), "remote", "add", "origin", "https://github.com/work-org/internal-app.git")
        unmapped_repo = self.code_dir / "third-party"
        self.run_cmd("git", "init", "-q", str(unmapped_repo))
        self.run_cmd(
            "git",
            "-C",
            str(unmapped_repo),
            "remote",
            "add",
            "origin",
            "https://github.com/someone-else/third-party.git",
        )
        doc = self.run_cmd("bash", str(DOCTOR), "--github-https")
        self.assertEqual(doc.returncode, 0, doc.stdout + doc.stderr)
        self.assertIn("== GitHub HTTPS credentials ==", doc.stdout)
        self.assertIn("ok: jasondockery is logged in to gh", doc.stdout)
        self.assertIn("ok: work-account is logged in to gh", doc.stdout)
        self.assertIn("ok: work-org uses work-account", doc.stdout)
        self.assertIn("ok: unmapped GitHub owner someone-else (skipped)", doc.stdout)
        self.assertIn(
            f"ok: Groundwork gh wrapper is installed at {self.gh_wrapper} and is first on PATH",
            doc.stdout,
        )
        self.assertNotIn("FAIL:", doc.stdout)
        self.assertNotIn("tok-", doc.stdout + doc.stderr)

        # Wrapper routes gh commands by repo owner, passes gh auth through,
        # and leaves explicit GH_TOKEN / GITHUB_TOKEN intact.
        routed = self.run_cmd("gh", "pr", "list", cwd=repo)
        self.assertEqual(routed.returncode, 0, routed.stderr)
        self.assertEqual(routed.stdout.strip(), "GH_TOKEN=tok-work-account GITHUB_TOKEN=")

        auth_pass = self.run_cmd("gh", "auth", "status", cwd=repo)
        self.assertEqual(auth_pass.returncode, 0, auth_pass.stderr)
        self.assertIn("GH_TOKEN=\n", auth_pass.stdout)

        explicit_gh = self.run_cmd("gh", "pr", "list", cwd=repo, env=dict(self.env, GH_TOKEN="explicit-tok"))
        self.assertEqual(explicit_gh.returncode, 0, explicit_gh.stderr)
        self.assertEqual(explicit_gh.stdout.strip(), "GH_TOKEN=explicit-tok GITHUB_TOKEN=")

        explicit_github = self.run_cmd(
            "gh", "pr", "list", cwd=repo, env=dict(self.env, GITHUB_TOKEN="explicit-github-tok")
        )
        self.assertEqual(explicit_github.returncode, 0, explicit_github.stderr)
        self.assertEqual(explicit_github.stdout.strip(), "GH_TOKEN= GITHUB_TOKEN=explicit-github-tok")

        # Re-rendering ~/.gitconfig with the wrapper first on PATH stays safe (no recursion).
        self._render_gitconfig()
        self.assertEqual(self.fill("someone-else/repo.git")["username"], "jasondockery")

    def test_logged_out_mapped_account_skips_cleanly_without_breaking_pushes(self) -> None:
        self.accounts_file.parent.mkdir(parents=True, exist_ok=True)
        self.accounts_file.write_text("work-org=work-account\n")
        env = dict(self.env, FAKE_GH_ACCOUNTS="jasondockery")

        res = self.run_cmd("bash", str(INSTALL), "--core-dir", str(CORE_CRED), env=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("work-account", res.stderr)
        self.assertIn("skipped", res.stderr)
        self.assertNotIn("tok-", res.stdout + res.stderr)
        # Owned file and wrapper were NOT written, so owner helper is not active and cannot quit=1.
        self.assertFalse(self.owned.exists())
        self.assertFalse(self.gh_wrapper.exists())

        # Existing HTTPS credential fill still works via fallback gh helper.
        got = self.fill("jasondockery/groundwork-mac.git", env=env)
        self.assertEqual(got["username"], "jasondockery")
        got_work = self.fill("work-org/internal-app.git", env=env)
        self.assertEqual(got_work["username"], "jasondockery")

        # Doctor stays read-only, notes the absent owned file, and emits no false FAIL lines.
        doc = self.run_cmd("bash", str(DOCTOR), "--github-https", env=env)
        self.assertEqual(doc.returncode, 0, doc.stdout + doc.stderr)
        self.assertIn("is absent", doc.stdout)
        self.assertIn("gh auth login", doc.stdout)
        self.assertNotIn("FAIL:", doc.stdout)
        self.assertNotIn("tok-", doc.stdout + doc.stderr)

    def test_post_install_logout_leaves_existing_owned_file_and_warns_accurately(self) -> None:
        self.accounts_file.parent.mkdir(parents=True, exist_ok=True)
        self.accounts_file.write_text("work-org=work-account\n")

        # Install while both accounts are logged in.
        res = self.run_cmd("bash", str(INSTALL), "--core-dir", str(CORE_CRED))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(self.owned.exists())
        before_bytes = self.owned.read_bytes()

        # Later, work-account logs out; rerunning install exits 0, leaves the owned file
        # unchanged, and warns accurately about fail-closed behavior (not "keep working").
        logged_out_env = dict(self.env, FAKE_GH_ACCOUNTS="jasondockery")
        res2 = self.run_cmd("bash", str(INSTALL), "--core-dir", str(CORE_CRED), env=logged_out_env)
        self.assertEqual(res2.returncode, 0, res2.stdout + res2.stderr)
        self.assertIn("work-account", res2.stderr)
        self.assertIn("already exists and was left unchanged", res2.stderr)
        self.assertIn("fail closed", res2.stderr)
        self.assertNotIn("keep working", res2.stderr)
        self.assertNotIn("tok-", res2.stdout + res2.stderr)
        self.assertEqual(self.owned.read_bytes(), before_bytes)

        # Mapped logged-out owner fails closed (quit=1), while logged-in and unmapped owners work.
        failed = self.run_cmd(
            "git",
            "credential",
            "fill",
            env=logged_out_env,
            input_text="protocol=https\nhost=github.com\npath=work-org/internal-app.git\n\n",
        )
        self.assertEqual(failed.returncode, 128)
        self.assertIn("told us to quit", failed.stderr)
        self.assertEqual(self.fill("jasondockery/groundwork-mac.git", env=logged_out_env)["username"], "jasondockery")
        self.assertEqual(self.fill("someone-else/repo.git", env=logged_out_env)["username"], "jasondockery")

        # Doctor invokes core's check-github-https.sh (file exists) and reports FAIL for work-account.
        doc = self.run_cmd("bash", str(DOCTOR), "--github-https", env=logged_out_env)
        self.assertEqual(doc.returncode, 0, doc.stdout + doc.stderr)
        self.assertIn("FAIL:", doc.stdout)
        self.assertIn("work-account, which is not logged in", doc.stdout)
        self.assertNotIn("tok-", doc.stdout + doc.stderr)

    def test_missing_gh_missing_core_and_bad_override_skip_cleanly(self) -> None:
        # Missing core dir skips cleanly.
        res = self.run_cmd("bash", str(INSTALL), "--core-dir", str(self.root / "no-such-core"))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(self.owned.exists())

        # Missing gh skips cleanly (use an isolated PATH with no gh, even when /usr/bin/gh exists).
        no_gh_bin = self.root / "no-gh-bin"
        no_gh_bin.mkdir()
        for tool in ("bash", "sh", "git", "tr", "sed", "env", "dirname"):
            found = subprocess.run(["which", tool], capture_output=True, text=True, check=False).stdout.strip()
            if found:
                (no_gh_bin / tool).symlink_to(found)
        no_gh_env = dict(self.env, PATH=str(no_gh_bin))
        res = self.run_cmd("bash", str(INSTALL), "--core-dir", str(CORE_CRED), env=no_gh_env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("gh not found", res.stdout)
        self.assertFalse(self.owned.exists())

        # Malformed override file warns, writes nothing, exits 0.
        self.accounts_file.parent.mkdir(parents=True, exist_ok=True)
        self.accounts_file.write_text("not-a-valid-line\n")
        res = self.run_cmd("bash", str(INSTALL), "--core-dir", str(CORE_CRED))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("expected OWNER=ACCOUNT", res.stderr)
        self.assertFalse(self.owned.exists())

    def test_cli_validation_and_run_after_template_syntax(self) -> None:
        # --help exits 0 and writes nothing.
        res = self.run_cmd("bash", str(INSTALL), "--help")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Usage:", res.stdout)
        self.assertFalse(self.owned.exists())

        # Unknown option exits 64 and writes nothing.
        res = self.run_cmd("bash", str(INSTALL), "--bogus")
        self.assertEqual(res.returncode, 64)
        self.assertFalse(self.owned.exists())

        # run_after template renders valid bash.
        rendered = self.run_cmd(
            "chezmoi",
            "--source",
            str(REPO / "home"),
            "execute-template",
            "--file",
            str(RUN_AFTER_TMPL),
        )
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        check = self.run_cmd("bash", "-n", input_text=rendered.stdout)
        self.assertEqual(check.returncode, 0, check.stderr)

    def test_non_groundwork_gh_not_overwritten_and_doctor_reports_wrapper_failures(self) -> None:
        self.local_bin.mkdir(parents=True, exist_ok=True)
        custom_body = "#!/bin/sh\necho custom-gh\n"
        self.gh_wrapper.write_text(custom_body)
        self.gh_wrapper.chmod(0o755)

        # Core refuses to overwrite a non-Groundwork gh; installer surfaces the message
        # and exits 0 so unrelated apply steps are not aborted.
        res = self.run_cmd("bash", str(INSTALL), "--core-dir", str(CORE_CRED))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("refusing to overwrite existing non-Groundwork file", res.stderr)
        self.assertEqual(self.gh_wrapper.read_text(), custom_body)
        self.assertFalse(self.owned.exists())

        # Doctor still reports the conflicting foreign ~/.local/bin/gh even before
        # github-https.gitconfig exists.
        doc_blocked = self.run_cmd("bash", str(DOCTOR), "--github-https")
        self.assertEqual(doc_blocked.returncode, 0, doc_blocked.stdout + doc_blocked.stderr)
        self.assertIn(f"FAIL: {self.gh_wrapper} exists and is not the Groundwork gh wrapper", doc_blocked.stdout)
        self.assertIn("fix:", doc_blocked.stdout)

        # Install cleanly after removing the custom file, then test doctor failure modes.
        self.gh_wrapper.unlink()
        res_ok = self.run_cmd("bash", str(INSTALL), "--core-dir", str(CORE_CRED))
        self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)
        self.assertTrue(self.gh_wrapper.exists())

        # Shadowed on PATH (real gh ahead of ~/.local/bin).
        shadow_env = dict(self.env, PATH=f"{self.bin_dir}:{self.local_bin}:{os.environ['PATH']}")
        doc_shadow = self.run_cmd("bash", str(DOCTOR), "--github-https", env=shadow_env)
        self.assertEqual(doc_shadow.returncode, 0, doc_shadow.stdout + doc_shadow.stderr)
        self.assertIn(f"FAIL: Groundwork gh wrapper at {self.gh_wrapper} is shadowed by {self.gh} on PATH", doc_shadow.stdout)
        self.assertIn("fix:", doc_shadow.stdout)

        # Missing wrapper while owned file exists.
        self.gh_wrapper.unlink()
        doc_missing = self.run_cmd("bash", str(DOCTOR), "--github-https")
        self.assertEqual(doc_missing.returncode, 0, doc_missing.stdout + doc_missing.stderr)
        self.assertIn(f"FAIL: Groundwork gh wrapper is not installed at {self.gh_wrapper}", doc_missing.stdout)
        self.assertIn("fix:", doc_missing.stdout)

        # Symlink at ~/.local/bin/gh (even pointing to gh-owner-wrapper.sh) is rejected
        # by both core setup and doctor.
        self.gh_wrapper.symlink_to(CORE_CRED / "gh-owner-wrapper.sh")
        res_sym = self.run_cmd("bash", str(INSTALL), "--core-dir", str(CORE_CRED))
        self.assertEqual(res_sym.returncode, 0, res_sym.stdout + res_sym.stderr)
        self.assertIn("refusing to overwrite existing non-Groundwork file", res_sym.stderr)
        doc_sym = self.run_cmd("bash", str(DOCTOR), "--github-https")
        self.assertEqual(doc_sym.returncode, 0, doc_sym.stdout + doc_sym.stderr)
        self.assertIn(f"FAIL: {self.gh_wrapper} is a symlink", doc_sym.stdout)
        self.assertIn("fix:", doc_sym.stdout)
        self.assertNotIn("ok: Groundwork gh wrapper", doc_sym.stdout)

        # Non-Groundwork file at ~/.local/bin/gh while owned file exists.
        self.gh_wrapper.unlink()
        self.gh_wrapper.write_text(custom_body)
        self.gh_wrapper.chmod(0o755)
        doc_foreign = self.run_cmd("bash", str(DOCTOR), "--github-https")
        self.assertEqual(doc_foreign.returncode, 0, doc_foreign.stdout + doc_foreign.stderr)
        self.assertIn(f"FAIL: {self.gh_wrapper} exists and is not the Groundwork gh wrapper", doc_foreign.stdout)
        self.assertIn("fix:", doc_foreign.stdout)

        # Binary (non-UTF-8) file at ~/.local/bin/gh under a UTF-8 locale must not
        # fail or emit "tr: Illegal byte sequence".
        self.gh_wrapper.unlink()
        self.gh_wrapper.write_bytes(b"\xcf\xfa\xed\xfe\x07\x00\x00\x01\x80\xffnot-utf8\n")
        self.gh_wrapper.chmod(0o755)
        doc_binary = self.run_cmd(
            "bash",
            str(DOCTOR),
            "--github-https",
            env={**self.env, "LC_ALL": "en_US.UTF-8", "LANG": "en_US.UTF-8"},
        )
        self.assertEqual(doc_binary.returncode, 0, doc_binary.stdout + doc_binary.stderr)
        self.assertIn(f"FAIL: {self.gh_wrapper} exists and is not the Groundwork gh wrapper", doc_binary.stdout)
        self.assertNotIn("Illegal byte sequence", doc_binary.stderr)

    def test_doctor_checks_non_interactive_zsh_c_gh_resolution(self) -> None:
        res = self.run_cmd("bash", str(INSTALL), "--core-dir", str(CORE_CRED))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(self.gh_wrapper.exists())

        if shutil.which("zsh"):
            # Unmanaged ~/.zshenv prepending fake Homebrew shadows ~/.local/bin/gh in zsh -c
            # even when the current shell's PATH has ~/.local/bin first.
            zshenv = self.home / ".zshenv"
            pro_style = (
                f'if [ -d "{self.bin_dir}" ]; then\n'
                f'  export PATH="{self.bin_dir}:$PATH"\n'
                "fi\n"
            )
            zshenv.write_text(pro_style)
            doc_shadow = self.run_cmd("bash", str(DOCTOR), "--github-https")
            self.assertEqual(doc_shadow.returncode, 0, doc_shadow.stdout + doc_shadow.stderr)
            self.assertIn(
                f"ok: Groundwork gh wrapper is installed at {self.gh_wrapper} and is first on PATH",
                doc_shadow.stdout,
            )
            self.assertIn(
                f"FAIL: non-interactive zsh -c resolves gh to {self.gh} instead of {self.gh_wrapper}",
                doc_shadow.stdout,
            )
            self.assertIn("~/.zshenv", doc_shadow.stdout)

            # After guarding ~/.zshenv with modify_dot_zshenv, zsh -c resolves the wrapper.
            guarded = self.run_cmd(str(MODIFY_ZSHENV), input_text=pro_style)
            self.assertEqual(guarded.returncode, 0, guarded.stderr)
            zshenv.write_text(guarded.stdout)
            doc_ok = self.run_cmd("bash", str(DOCTOR), "--github-https")
            self.assertEqual(doc_ok.returncode, 0, doc_ok.stdout + doc_ok.stderr)
            self.assertIn(
                f"ok: non-interactive zsh -c resolves gh to {self.gh_wrapper}",
                doc_ok.stdout,
            )
            self.assertNotIn("FAIL:", doc_ok.stdout)

            # If ~/.zshenv strips gh from PATH completely, doctor reports missing gh in zsh -c.
            zshenv.write_text("export PATH=/nonexistent\n")
            doc_missing = self.run_cmd("bash", str(DOCTOR), "--github-https")
            self.assertEqual(doc_missing.returncode, 0, doc_missing.stdout + doc_missing.stderr)
            self.assertIn(
                f"FAIL: non-interactive zsh -c did not find gh on PATH (expected {self.gh_wrapper})",
                doc_missing.stdout,
            )
            self.assertIn("~/.zshenv", doc_missing.stdout)
            zshenv.unlink()

        # When zsh is absent from PATH, the non-interactive zsh check skips cleanly.
        no_zsh_bin = self.root / "no-zsh-bin"
        no_zsh_bin.mkdir()
        for tool in (
            "bash", "sh", "git", "tr", "sed", "env", "dirname", "basename",
            "dd", "awk", "grep", "head", "cat", "uname", "cut", "sort", "od",
            "find", "mktemp", "rm", "mkdir", "chmod", "mv",
        ):
            found = shutil.which(tool)
            if found:
                (no_zsh_bin / tool).symlink_to(found)
        no_zsh_env = dict(self.env, PATH=f"{self.local_bin}:{self.bin_dir}:{no_zsh_bin}")
        doc_no_zsh = self.run_cmd("bash", str(DOCTOR), "--github-https", env=no_zsh_env)
        self.assertEqual(doc_no_zsh.returncode, 0, doc_no_zsh.stdout + doc_no_zsh.stderr)
        self.assertIn("ok: non-interactive zsh -c gh check skipped (zsh not found on PATH)", doc_no_zsh.stdout)
        self.assertNotIn("FAIL:", doc_no_zsh.stdout)


if __name__ == "__main__":
    unittest.main()

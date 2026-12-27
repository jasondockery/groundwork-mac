#!/usr/bin/env python3
"""Unit tests for scripts/check-docker-build-affected."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import pathlib
import subprocess
import tempfile
import unittest


REPO = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts/check-docker-build-affected"


def load_module():
    loader = importlib.machinery.SourceFileLoader("check_docker_build_affected", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class DockerBuildAffectedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = load_module()

    def test_empty_single_and_multiple_path_classification(self) -> None:
        self.assertEqual(self.mod.classify_paths([]), (False, []))
        self.assertEqual(self.mod.classify_paths(["AGENTS.md"]), (False, []))
        self.assertEqual(
            self.mod.classify_paths(["docs/index.html", "specs/verification-and-proof.md"]),
            (False, []),
        )
        for affected in (
            "Dockerfile",
            ".dockerignore",
            ".chezmoiroot",
            ".chezmoiversion",
            "core",
            "docker/install-headless-tools.sh",
            "docker/chezmoi.headless.toml",
            "home/dot_zshrc.tmpl",
            "home/dot_local/bin/executable_update-all",
            "scripts/smoke-docker-image",
            "scripts/test-developer-tool-visibility",
            "scripts/.developer-tool-surface-test.zsh",
            "scripts/verify-docker-image",
            "scripts/check-docker-build-affected",
            ".github/workflows/ci.yml",
        ):
            with self.subTest(affected=affected):
                should_build, matched = self.mod.classify_paths(["docs/index.html", affected])
                self.assertTrue(should_build)
                self.assertEqual(matched, [affected])

    def test_non_pr_and_malformed_inputs_fail_closed(self) -> None:
        for event in ("workflow_dispatch", "", "schedule"):
            should_build, _, _ = self.mod.classify_git_event(
                repo=REPO, event=event, base_sha="aaaaaaa", head_sha="bbbbbbb"
            )
            self.assertTrue(should_build, event)

        for event in ("pull_request", "push"):
            for base_sha, head_sha in (
                ("", "aaaaaaa"),
                ("aaaaaaa", ""),
                ("not-a-sha", "aaaaaaa"),
                ("aaaaaaa", "zzzzzzz"),
                ("0000000000000000000000000000000000000000", "1111111111111111111111111111111111111111"),
            ):
                with self.subTest(event=event, base_sha=base_sha, head_sha=head_sha):
                    should_build, _, _ = self.mod.classify_git_event(
                        repo=REPO, event=event, base_sha=base_sha, head_sha=head_sha
                    )
                    self.assertTrue(should_build)

    def test_real_git_diff_and_github_output_serialization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.com"], check=True)
            (root / "AGENTS.md").write_text("base\n", encoding="utf-8")
            (root / "home").mkdir()
            (root / "home/file.txt").write_text("base\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "."], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "base"], check=True)
            base_sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()

            (root / "AGENTS.md").write_text("docs change\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "commit", "-qam", "docs"], check=True)
            docs_sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()

            gh_out = root / "gh_output.txt"
            res = subprocess.run(
                [
                    "python3",
                    "-B",
                    str(SCRIPT),
                    "--repo",
                    str(root),
                    "--event",
                    "pull_request",
                    "--base-sha",
                    base_sha,
                    "--head-sha",
                    docs_sha,
                    "--github-output",
                    str(gh_out),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("should_build=false\n", gh_out.read_text(encoding="utf-8"))

            (root / "home/file.txt").write_text("image change\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "commit", "-qam", "home"], check=True)
            home_sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()

            should_build, reason, matched = self.mod.classify_git_event(
                repo=root, event="pull_request", base_sha=base_sha, head_sha=home_sha
            )
            self.assertTrue(should_build, reason)
            self.assertEqual(matched, ["home/file.txt"])

            # F2 regression: renaming a file OUT of home/ into a non-image path
            # must still trigger docker-build (--no-renames preserves the deleted
            # pre-image path).
            (root / "docs").mkdir()
            subprocess.run(["git", "-C", str(root), "mv", "home/file.txt", "docs/file.txt"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "move out of home"], check=True)
            rename_sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
            should_build, reason, matched = self.mod.classify_git_event(
                repo=root, event="pull_request", base_sha=home_sha, head_sha=rename_sha
            )
            self.assertTrue(should_build, reason)
            self.assertIn("home/file.txt", matched)

            # F2 regression: non-ASCII path under home/ must not be quoted away
            # by Git's default core.quotePath=true.
            (root / "home/café.txt").write_text("unicode\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "home/café.txt"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-qm", "non-ascii home file"], check=True)
            unicode_sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
            should_build, reason, matched = self.mod.classify_git_event(
                repo=root, event="pull_request", base_sha=rename_sha, head_sha=unicode_sha
            )
            self.assertTrue(should_build, reason)
            self.assertEqual(matched, ["home/café.txt"])

            # Push events: without verified prior build context, fail closed.
            should_build, reason, _ = self.mod.classify_git_event(
                repo=root, event="push", base_sha=base_sha, head_sha=docs_sha
            )
            self.assertTrue(should_build, reason)
            self.assertIn("fail closed", reason)

            # Push events: fake GitHub API where base_sha actually built + smoked
            # -> unaffected docs push skips.
            def fake_api_base_built(url: str, _token: str) -> dict:
                if "/workflows/" in url:
                    return {"workflow_runs": [{"id": 101, "head_sha": base_sha}]}
                return {
                    "jobs": [
                        {
                            "name": "docker-build",
                            "status": "completed",
                            "conclusion": "success",
                            "steps": [
                                {"name": "Build amd64 image", "status": "completed", "conclusion": "success"},
                                {
                                    "name": "Smoke test and dispose exact image ID",
                                    "status": "completed",
                                    "conclusion": "success",
                                },
                            ],
                        }
                    ]
                }

            should_build, reason, matched = self.mod.classify_git_event(
                repo=root,
                event="push",
                base_sha=base_sha,
                head_sha=docs_sha,
                github_repository="jasondockery/groundwork-mac",
                branch="main",
                github_token="test-token",
                api_get=fake_api_base_built,
            )
            self.assertFalse(should_build, reason)
            self.assertEqual(matched, [])
            self.assertIn(base_sha[:7], reason)

            # Push events: a skipped docker-build run does NOT count as proof
            # that the image was built (must fail closed).
            def fake_api_only_skipped(url: str, _token: str) -> dict:
                if "/workflows/" in url:
                    return {"workflow_runs": [{"id": 102, "head_sha": base_sha}]}
                return {
                    "jobs": [
                        {
                            "name": "docker-build",
                            "status": "completed",
                            "conclusion": "success",
                            "steps": [
                                {"name": "Build amd64 image", "status": "completed", "conclusion": "skipped"},
                                {
                                    "name": "Smoke test and dispose exact image ID",
                                    "status": "completed",
                                    "conclusion": "skipped",
                                },
                            ],
                        }
                    ]
                }

            should_build, reason, _ = self.mod.classify_git_event(
                repo=root,
                event="push",
                base_sha=base_sha,
                head_sha=docs_sha,
                github_repository="jasondockery/groundwork-mac",
                branch="main",
                github_token="test-token",
                api_get=fake_api_only_skipped,
            )
            self.assertTrue(should_build, reason)
            self.assertIn("non-skipped", reason)

            # Push events: if home_sha failed (or never completed) and a later
            # docs-only push lands on top of home_sha, diffing against the last
            # verified build (base_sha) catches home_sha's image change!
            (root / "AGENTS.md").write_text("docs after failed home\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "commit", "-qam", "docs after home"], check=True)
            docs_after_home_sha = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
            ).strip()

            should_build, reason, matched = self.mod.classify_git_event(
                repo=root,
                event="push",
                base_sha=home_sha,
                head_sha=docs_after_home_sha,
                github_repository="jasondockery/groundwork-mac",
                branch="main",
                github_token="test-token",
                api_get=fake_api_base_built,
            )
            self.assertTrue(should_build, reason)
            self.assertIn("home/file.txt", matched)

            # Push events: API failure fails closed.
            def fake_api_error(_url: str, _token: str) -> dict:
                raise OSError("network down")

            should_build, reason, _ = self.mod.classify_git_event(
                repo=root,
                event="push",
                base_sha=base_sha,
                head_sha=docs_sha,
                github_repository="jasondockery/groundwork-mac",
                branch="main",
                github_token="test-token",
                api_get=fake_api_error,
            )
            self.assertTrue(should_build, reason)
            self.assertIn("fail closed", reason)

            # Push events: non-ancestor (reversed/rewritten) history fails closed.
            should_build, reason, _ = self.mod.classify_git_event(
                repo=root,
                event="push",
                base_sha=home_sha,
                head_sha=base_sha,
                verified_base_sha=base_sha,
            )
            self.assertTrue(should_build, reason)
            self.assertIn("not an ancestor", reason)

    def test_static_check_passes_on_repo_and_catches_uncovered_copy_source(self) -> None:
        self.assertEqual(self.mod.run_static_check(REPO), [])
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "docker").mkdir()
            (root / "docker/install-headless-tools.sh").write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
            (root / "untracked-input.txt").write_text("hi\n", encoding="utf-8")
            (root / "Dockerfile").write_text(
                "# syntax=docker/dockerfile:1.29@sha256:" + "a" * 64 + "\n"
                "FROM ubuntu:26.04@sha256:" + "b" * 64 + "\n"
                "COPY untracked-input.txt /tmp/untracked-input.txt\n",
                encoding="utf-8",
            )
            errors = self.mod.run_static_check(root)
            self.assertTrue(
                any("not covered by check-docker-build-affected" in err for err in errors),
                errors,
            )

            # Multi-stage Dockerfile: internal stage reference passes; unpinned
            # external stage fails.
            (root / "Dockerfile").write_text(
                "# syntax=docker/dockerfile:1.29@sha256:" + "a" * 64 + "\n"
                "FROM ubuntu:26.04@sha256:" + "b" * 64 + " AS base\n"
                "COPY docker/install-headless-tools.sh /tmp/install-headless-tools.sh\n"
                "FROM base AS final\n",
                encoding="utf-8",
            )
            self.assertEqual(self.mod.run_static_check(root), [])

            (root / "Dockerfile").write_text(
                "# syntax=docker/dockerfile:1.29@sha256:" + "a" * 64 + "\n"
                "FROM ubuntu:26.04 AS base\n"
                "COPY docker/install-headless-tools.sh /tmp/install-headless-tools.sh\n",
                encoding="utf-8",
            )
            errors = self.mod.run_static_check(root)
            self.assertTrue(
                any("not digest-pinned" in err for err in errors),
                errors,
            )


if __name__ == "__main__":
    unittest.main()

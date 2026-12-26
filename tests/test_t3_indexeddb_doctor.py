#!/usr/bin/env python3
"""Read-only T3 Code IndexedDB disk-usage check in groundwork-doctor."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LIB = REPO / "home/dot_local/share/groundwork/lib/coding-cli-ownership.sh"
DOCTOR = REPO / "home/dot_local/bin/executable_groundwork-doctor"


class T3IndexedDbDoctorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="groundwork-t3-idb-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir(parents=True)
        share = self.home / ".local/share/groundwork/lib"
        share.mkdir(parents=True)
        shutil.copy(LIB, share / LIB.name)
        self.tools = self.root / "tools"
        self.tools.mkdir()
        for name in ("dirname", "basename", "readlink", "cat", "sed", "uname", "du", "awk"):
            found = shutil.which(name)
            self.assertIsNotNone(found, f"missing required tool: {name}")
            (self.tools / name).symlink_to(found)
        self.base_env = {
            "HOME": str(self.home),
            "PATH": str(self.tools),
        }

    def run_helper(self, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(self.base_env)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["/bin/bash", "-c", 'set -euo pipefail; . "$1"; gw_t3_indexeddb_report', "test", str(LIB)],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def make_fake_du(self, kib: int) -> Path:
        fake_bin = self.root / "fake-du-bin"
        fake_bin.mkdir(exist_ok=True)
        du_script = fake_bin / "du"
        du_script.write_text(f"#!/bin/bash\nprintf '%s\\t%s\\n' {kib} \"$2\"\n", encoding="utf-8")
        du_script.chmod(0o755)
        return fake_bin

    def test_absent_directory_is_noop_on_macos_and_linux(self) -> None:
        for os_name in ("Darwin", "Linux", "FreeBSD"):
            with self.subTest(os_name=os_name):
                result = self.run_helper({"GROUNDWORK_DOCTOR_OS": os_name})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "")

    def test_macos_path_below_threshold_reports_ok_without_warning(self) -> None:
        idb = self.home / "Library/Application Support/t3code-v2/IndexedDB"
        idb.mkdir(parents=True)
        payload = idb / "000001.ldb"
        payload.write_bytes(b"x" * 4096)

        result = self.run_helper({"GROUNDWORK_DOCTOR_OS": "Darwin"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("T3 Code: IndexedDB cache is ", result.stdout)
        self.assertIn(str(idb), result.stdout)
        self.assertIn("threshold 512 MiB", result.stdout)
        self.assertNotIn("T3 Code warning:", result.stdout)
        self.assertEqual(payload.read_bytes(), b"x" * 4096)

    def test_linux_default_and_xdg_config_paths(self) -> None:
        default_idb = self.home / ".config/t3code-v2/IndexedDB"
        default_idb.mkdir(parents=True)
        (default_idb / "000001.ldb").write_bytes(b"a" * 2048)

        result = self.run_helper({"GROUNDWORK_DOCTOR_OS": "Linux"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(default_idb), result.stdout)
        self.assertNotIn("T3 Code warning:", result.stdout)

        xdg = self.root / "xdg-custom"
        xdg_idb = xdg / "t3code-v2/IndexedDB"
        xdg_idb.mkdir(parents=True)
        (xdg_idb / "000001.ldb").write_bytes(b"b" * 2048)

        result_xdg = self.run_helper({"GROUNDWORK_DOCTOR_OS": "Linux", "XDG_CONFIG_HOME": str(xdg)})
        self.assertEqual(result_xdg.returncode, 0, result_xdg.stderr)
        self.assertIn(str(xdg_idb), result_xdg.stdout)
        self.assertNotIn("T3 Code warning:", result_xdg.stdout)

    def test_default_512_mib_boundary_exact_vs_above(self) -> None:
        idb = self.home / "Library/Application Support/t3code-v2/IndexedDB"
        idb.mkdir(parents=True)
        marker = idb / "CURRENT"
        marker.write_text("MANIFEST-000001\n", encoding="utf-8")

        # Exactly 512 MiB (524288 KiB) does NOT warn ("warns above 512 MiB").
        fake_exact = self.make_fake_du(512 * 1024)
        res_exact = self.run_helper({
            "GROUNDWORK_DOCTOR_OS": "Darwin",
            "PATH": f"{fake_exact}:{self.tools}",
        })
        self.assertEqual(res_exact.returncode, 0, res_exact.stderr)
        self.assertIn("T3 Code: IndexedDB cache is 512.0 MiB", res_exact.stdout)
        self.assertNotIn("T3 Code warning:", res_exact.stdout)

        # 512 MiB + 1 KiB (524289 KiB) DOES warn with the safe recovery instructions.
        fake_over = self.make_fake_du(512 * 1024 + 1)
        res_over = self.run_helper({
            "GROUNDWORK_DOCTOR_OS": "Darwin",
            "PATH": f"{fake_over}:{self.tools}",
        })
        self.assertEqual(res_over.returncode, 0, res_over.stderr)
        self.assertIn("T3 Code warning: IndexedDB cache is 512.0 MiB", res_over.stdout)
        self.assertIn("above the 512 MiB threshold", res_over.stdout)
        self.assertIn("Confirm your threads are synced", res_over.stdout)
        self.assertIn("DevTools → Application → IndexedDB → t3code:connection-runtime", res_over.stdout)
        self.assertIn('Clear ONLY the "thread" object store', res_over.stdout)
        self.assertIn("NEVER delete the whole t3code:connection-runtime database", res_over.stdout)
        self.assertIn('"catalog" object store holds connection profiles, credentials, and remote tokens', res_over.stdout)
        # Non-invasive: existing file is untouched.
        self.assertEqual(marker.read_text(encoding="utf-8"), "MANIFEST-000001\n")

    def test_real_du_over_override_threshold_and_invalid_threshold_fallback(self) -> None:
        idb = self.home / ".config/t3code-v2/IndexedDB"
        idb.mkdir(parents=True)
        blob = idb / "blob.bin"
        blob.write_bytes(b"\x01" * (1536 * 1024))  # 1.5 MiB

        res_warn = self.run_helper({
            "GROUNDWORK_DOCTOR_OS": "Linux",
            "GROUNDWORK_T3_INDEXEDDB_WARN_MIB": "1",
        })
        self.assertEqual(res_warn.returncode, 0, res_warn.stderr)
        self.assertIn("T3 Code warning: IndexedDB cache is ", res_warn.stdout)
        self.assertIn("above the 1 MiB threshold", res_warn.stdout)
        self.assertIn('Clear ONLY the "thread" object store', res_warn.stdout)

        # Invalid override falls back to 512 MiB, so 1.5 MiB does not warn.
        res_fallback = self.run_helper({
            "GROUNDWORK_DOCTOR_OS": "Linux",
            "GROUNDWORK_T3_INDEXEDDB_WARN_MIB": "not-a-number",
        })
        self.assertEqual(res_fallback.returncode, 0, res_fallback.stderr)
        self.assertIn("threshold 512 MiB", res_fallback.stdout)
        self.assertNotIn("T3 Code warning:", res_fallback.stdout)

    def test_doctor_ai_tools_runs_indexeddb_check(self) -> None:
        idb = self.home / ".config/t3code-v2/IndexedDB"
        idb.mkdir(parents=True)
        (idb / "blob.bin").write_bytes(b"\x02" * (1536 * 1024))

        env = dict(self.base_env)
        env["GROUNDWORK_DOCTOR_OS"] = "Linux"
        env["GROUNDWORK_T3_INDEXEDDB_WARN_MIB"] = "1"
        result = subprocess.run(
            ["/bin/bash", str(DOCTOR), "--ai-tools"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("== AI tools ==", result.stdout)
        self.assertIn("T3 Code warning: IndexedDB cache is ", result.stdout)
        self.assertIn("NEVER delete the whole t3code:connection-runtime database", result.stdout)


if __name__ == "__main__":
    unittest.main()

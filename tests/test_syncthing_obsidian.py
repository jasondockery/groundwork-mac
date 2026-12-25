#!/usr/bin/env python3
"""Tests for groundwork-syncthing-pair and the groundwork-obsidian Syncthing contract.

Uses a fake Syncthing HTTP REST server and fake syncthing binary with HOME and
all XDG directories isolated under temporary directories. Never touches real
devices, real Syncthing state, or real Obsidian vaults.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.parse

REPO = Path(__file__).resolve().parents[1]
SOURCE = REPO / "home/dot_local/bin/executable_groundwork-syncthing-pair"
DOCTOR = REPO / "home/dot_local/bin/executable_groundwork-doctor"
BREWFILE = REPO / "home/dot_config/homebrew/Brewfile.tmpl"
HOOK = REPO / "home/run_after_42-syncthing-obsidian.sh.tmpl"

loader = SourceFileLoader("syncthing_pair", str(SOURCE))
spec = importlib.util.spec_from_loader(loader.name, loader)
sp = importlib.util.module_from_spec(spec)
loader.exec_module(sp)

MY_DEVICE_ID = "AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA"
PEER_DEVICE_ID = "BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB"
OTHER_DEVICE_ID = "CCCCCCC-CCCCCCC-CCCCCCC-CCCCCCC-CCCCCCC-CCCCCCC-CCCCCCC-CCCCCCC"
API_KEY = "test-only-local-api-key-never-printed"


class FakeSyncthingState:
    def __init__(self, *, version: str = "v2.1.7", gui_address: str = "127.0.0.1:8384"):
        self.version = version
        self.gui_address = gui_address
        self.api_key = API_KEY
        self.my_id = MY_DEVICE_ID
        self.devices: dict[str, dict[str, object]] = {
            MY_DEVICE_ID: {
                "deviceID": MY_DEVICE_ID,
                "name": "this-mac",
                "addresses": ["dynamic"],
                "allowedNetworks": [],
                "autoAcceptFolders": False,
                "introducer": False,
            }
        }
        self.folders: dict[str, dict[str, object]] = {}
        self.connections: dict[str, dict[str, object]] = {}
        self.db_status: dict[str, dict[str, object]] = {}
        self.db_completion: dict[str, dict[str, object]] = {}
        self.local_changed: dict[str, list[dict[str, object]]] = {}
        self.db_files: dict[tuple[str, str], dict[str, object]] = {}
        self.default_folder_devices: list[dict[str, object]] = [{"deviceID": MY_DEVICE_ID}]
        self.requests: list[tuple[str, str, object]] = []
        self.stignore_on_obsidian_post: str | None = None


class FakeSyncthingServer:
    def __init__(self, state: FakeSyncthingState):
        self.state = state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: object) -> None:
                pass

            def _send_json(self, code: int, payload: object) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _auth(self) -> bool:
                if self.headers.get("X-API-Key") != state.api_key:
                    self._send_json(403, {"error": "forbidden"})
                    return False
                return True

            def _read_body(self) -> object:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0:
                    return None
                return json.loads(self.rfile.read(length).decode("utf-8"))

            def do_GET(self) -> None:
                if not self._auth():
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)
                state.requests.append(("GET", self.path, None))

                if path == "/rest/system/version":
                    self._send_json(200, {"version": state.version})
                elif path == "/rest/system/status":
                    self._send_json(200, {"myID": state.my_id, "startTime": "2026-10-31T00:00:00Z"})
                elif path == "/rest/system/connections":
                    self._send_json(200, {"connections": state.connections})
                elif path == "/rest/config/gui":
                    self._send_json(200, {"address": state.gui_address})
                elif path == "/rest/config/defaults/device":
                    self._send_json(
                        200,
                        {
                            "deviceID": "",
                            "name": "",
                            "addresses": ["dynamic"],
                            "allowedNetworks": [],
                            "autoAcceptFolders": False,
                            "introducer": False,
                        },
                    )
                elif path == "/rest/config/defaults/folder":
                    self._send_json(
                        200,
                        {
                            "id": "",
                            "label": "",
                            "path": "",
                            "type": "sendreceive",
                            "paused": False,
                            "devices": list(state.default_folder_devices),
                            "versioning": {"type": "", "params": {}},
                        },
                    )
                elif path == "/rest/config/devices":
                    self._send_json(200, list(state.devices.values()))
                elif path.startswith("/rest/config/devices/"):
                    did = urllib.parse.unquote(path.split("/rest/config/devices/", 1)[1])
                    if did in state.devices:
                        self._send_json(200, state.devices[did])
                    else:
                        self._send_json(404, {"error": "not found"})
                elif path == "/rest/config/folders":
                    self._send_json(200, list(state.folders.values()))
                elif path.startswith("/rest/config/folders/"):
                    fid = urllib.parse.unquote(path.split("/rest/config/folders/", 1)[1])
                    if fid in state.folders:
                        self._send_json(200, state.folders[fid])
                    else:
                        self._send_json(404, {"error": "not found"})
                elif path == "/rest/db/status":
                    fid = (query.get("folder") or [""])[0]
                    default_status = {
                        "state": "idle",
                        "globalFiles": 0,
                        "needTotalItems": 0,
                        "pullErrors": 0,
                    }
                    self._send_json(200, state.db_status.get(fid, default_status))
                elif path == "/rest/db/completion":
                    fid = (query.get("folder") or [""])[0]
                    self._send_json(200, state.db_completion.get(fid, {"completion": 100}))
                elif path == "/rest/db/localchanged":
                    fid = (query.get("folder") or [""])[0]
                    page = int((query.get("page") or ["1"])[0])
                    perpage = int((query.get("perpage") or ["65536"])[0])
                    items = state.local_changed.get(fid, [])
                    start = (page - 1) * perpage
                    self._send_json(200, {"files": items[start : start + perpage]})
                elif path == "/rest/db/file":
                    fid = (query.get("folder") or [""])[0]
                    fname = (query.get("file") or [""])[0]
                    self._send_json(200, state.db_files.get((fid, fname), {"global": {"name": ""}}))
                else:
                    self._send_json(404, {"error": f"unknown path {path}"})

            def do_POST(self) -> None:
                if not self._auth():
                    return
                body = self._read_body()
                state.requests.append(("POST", self.path, body))
                if self.path == "/rest/config/devices" and isinstance(body, dict):
                    state.devices[str(body["deviceID"])] = body
                    self._send_json(200, body)
                elif self.path == "/rest/config/folders" and isinstance(body, dict):
                    fid = str(body["id"])
                    if fid == sp.FOLDER_OBSIDIAN:
                        stignore = Path(str(body["path"])) / ".stignore"
                        state.stignore_on_obsidian_post = (
                            stignore.read_text(encoding="utf-8") if stignore.is_file() else None
                        )
                    state.folders[fid] = body
                    self._send_json(200, body)
                elif self.path.startswith("/rest/db/revert"):
                    raise AssertionError("Groundwork must never call /rest/db/revert on groundwork-obsidian")
                else:
                    self._send_json(404, {"error": f"unknown POST {self.path}"})

            def do_PUT(self) -> None:
                if not self._auth():
                    return
                body = self._read_body()
                state.requests.append(("PUT", self.path, body))
                if self.path.startswith("/rest/config/devices/") and isinstance(body, dict):
                    did = urllib.parse.unquote(self.path.split("/rest/config/devices/", 1)[1])
                    state.devices[did] = body
                    self._send_json(200, body)
                elif self.path.startswith("/rest/config/folders/") and isinstance(body, dict):
                    fid = urllib.parse.unquote(self.path.split("/rest/config/folders/", 1)[1])
                    state.folders[fid] = body
                    self._send_json(200, body)
                else:
                    self._send_json(404, {"error": f"unknown PUT {self.path}"})

            def do_PATCH(self) -> None:
                if not self._auth():
                    return
                body = self._read_body()
                state.requests.append(("PATCH", self.path, body))
                if self.path.startswith("/rest/config/folders/") and isinstance(body, dict):
                    fid = urllib.parse.unquote(self.path.split("/rest/config/folders/", 1)[1])
                    if fid not in state.folders:
                        self._send_json(404, {"error": "not found"})
                        return
                    merged = dict(state.folders[fid])
                    merged.update(body)
                    state.folders[fid] = merged
                    self._send_json(200, merged)
                else:
                    self._send_json(404, {"error": f"unknown PATCH {self.path}"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class SyncthingObsidianTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.install_fake_syncthing("v2.1.7")

        env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.root / "xdg-config"),
            "XDG_STATE_HOME": str(self.root / "xdg-state"),
            "XDG_CACHE_HOME": str(self.root / "xdg-cache"),
            "XDG_DATA_HOME": str(self.root / "xdg-data"),
            "PATH": f"{self.bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        }
        self.env_patch = patch.dict(os.environ, env, clear=False)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        os.environ.pop("STGUIADDRESS", None)

        self.state = FakeSyncthingState()
        self.server = FakeSyncthingServer(self.state)
        self.addCleanup(self.server.close)

        self.write_syncthing_config()

    def install_fake_syncthing(self, version: str) -> None:
        script = self.bin_dir / "syncthing"
        script.write_text(
            "#!/usr/bin/env bash\n"
            'case "${1:-}" in\n'
            f'  --version) echo \'syncthing {version} "Test" (go1.24 darwin-arm64)\' ;;\n'
            f'  device-id|--device-id) echo "{MY_DEVICE_ID}" ;;\n'
            '  *) exit 1 ;;\n'
            'esac\n',
            encoding="utf-8",
        )
        script.chmod(0o755)

    def write_syncthing_config(self, *, gui_address: str = "127.0.0.1:8384", mode: int = 0o600) -> Path:
        cfg_dir = sp.syncthing_config_dir()
        cfg_dir.mkdir(parents=True, exist_ok=True)
        config_xml = cfg_dir / "config.xml"
        config_xml.write_text(
            f"<configuration><gui><address>{gui_address}</address><apikey>{API_KEY}</apikey></gui></configuration>\n",
            encoding="utf-8",
        )
        config_xml.chmod(mode)
        key_pem = cfg_dir / "key.pem"
        key_pem.write_text("PRIVATE KEY PLACEHOLDER\n", encoding="utf-8")
        key_pem.chmod(mode)
        return cfg_dir

    def make_vault(self, rel: str = "Notes/MainVault") -> Path:
        vault = self.home / rel
        (vault / ".obsidian").mkdir(parents=True, exist_ok=True)
        (vault / "Welcome.md").write_text("# Welcome\n", encoding="utf-8")
        return vault

    def invoke(self, argv: list[str], *, tty: bool = False, stdin_text: str = "") -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        stdin = io.StringIO(stdin_text)
        stdin.isatty = lambda: tty  # type: ignore[method-assign]
        stdout.isatty = lambda: tty  # type: ignore[method-assign]
        real_connect = sp.SyncthingClient._connect
        server_port = self.server.port

        def redirected_connect(client_self: object) -> http.client.HTTPConnection:
            self.assertEqual(client_self.host, "127.0.0.1")
            self.assertEqual(client_self.port, 8384)
            return http.client.HTTPConnection("127.0.0.1", server_port, timeout=client_self.timeout)

        with patch.object(sp.SyncthingClient, "_connect", redirected_connect), \
                patch.object(sp, "is_wsl", return_value=False), \
                patch.object(sp.sys, "stdin", stdin), \
                patch.object(sp.sys, "stdout", stdout), \
                patch.object(sp.sys, "stderr", stderr):
            try:
                code = sp.main(argv)
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        _ = real_connect
        return code, stdout.getvalue(), stderr.getvalue()

    def test_help_and_invalid_arguments_make_zero_calls(self) -> None:
        for argv, expected in (
            (["--help"], 0),
            (["--bogus"], 64),
            (["obsidian-vault"], 64),
            (["obsidian-vault", "--none", "--clear"], 64),
            (["obsidian-vault", "/tmp/x", "--none"], 64),
            (["add", "--device-id", PEER_DEVICE_ID], 64),
        ):
            with self.subTest(argv=argv):
                self.state.requests.clear()
                code, _out, _err = self.invoke(argv)
                self.assertEqual(code, expected)
                self.assertEqual(self.state.requests, [])

    def test_show_prints_only_device_id(self) -> None:
        code, out, err = self.invoke(["show"])
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), MY_DEVICE_ID)
        self.assertNotIn(API_KEY, out + err)

    def test_rejects_old_syncthing_binary_and_api(self) -> None:
        self.install_fake_syncthing("v2.1.1")
        code, _out, err = self.invoke(["show"])
        self.assertEqual(code, 1)
        self.assertIn("2.1.2", err)

        self.install_fake_syncthing("v2.1.7")
        self.state.version = "v2.1.1"
        code, _out, err = self.invoke(
            ["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"]
        )
        self.assertEqual(code, 1)
        self.assertIn("2.1.2", err)

    def test_rejects_bad_config_mode_and_gui_override(self) -> None:
        self.write_syncthing_config(mode=0o644)
        code, _out, err = self.invoke(
            ["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"]
        )
        self.assertEqual(code, 1)
        self.assertIn("0600", err)

        self.write_syncthing_config(mode=0o600)
        with patch.dict(os.environ, {"STGUIADDRESS": "0.0.0.0:8384"}):
            code, _out, err = self.invoke(
                ["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"]
            )
        self.assertEqual(code, 1)
        self.assertIn("STGUIADDRESS", err)

    def test_obsidian_vault_path_validation_and_persistence(self) -> None:
        vault = self.make_vault("Notes/MyVault")
        code, out, err = self.invoke(["obsidian-vault", str(vault)])
        self.assertEqual(code, 0, err)
        self.assertIn(sp.OBSIDIAN_VAULT_KEY, out)
        state_file = sp.state_path()
        self.assertEqual(stat.S_IMODE(state_file.stat().st_mode), 0o600)
        self.assertEqual(sp.get_saved_obsidian_vault(), os.path.realpath(str(vault)))

        # --none and --clear
        self.assertEqual(self.invoke(["obsidian-vault", "--none"])[0], 0)
        self.assertEqual(sp.get_saved_obsidian_vault(), "none")
        self.assertEqual(self.invoke(["obsidian-vault", "--clear"])[0], 0)
        self.assertIsNone(sp.get_saved_obsidian_vault())

        # Reject invalid paths without creating anything
        missing = self.home / "Notes/DoesNotExist"
        shared_inside = self.home / "Shared/Vault"
        (shared_inside / ".obsidian").mkdir(parents=True)
        icloud_vault = self.home / "Library/Mobile Documents/com~apple~CloudDocs/Obsidian/V"
        (icloud_vault / ".obsidian").mkdir(parents=True)
        no_obsidian = self.home / "Notes/PlainDir"
        no_obsidian.mkdir(parents=True)
        symlink_to_icloud = self.home / "Notes/LinkToIcloud"
        symlink_to_icloud.symlink_to(icloud_vault)

        for bad in (
            "relative/path",
            str(self.home),
            str(self.root / "outside"),
            str(self.home / "Shared"),
            str(shared_inside),
            str(icloud_vault),
            str(symlink_to_icloud),
            str(missing),
            str(no_obsidian),
        ):
            with self.subTest(bad=bad):
                code, _out, _err = self.invoke(["obsidian-vault", bad])
                self.assertEqual(code, 1)
        self.assertFalse(missing.exists())

    def test_darwin_case_insensitive_shared_rejection(self) -> None:
        lower_shared = self.home / "shared/Vault"
        (lower_shared / ".obsidian").mkdir(parents=True)
        with patch.object(sp.platform, "system", return_value="Darwin"):
            ok, reason, _ = sp.validate_obsidian_vault_path(str(lower_shared))
        self.assertFalse(ok)
        self.assertIn("~/Shared", reason)

    def test_add_writes_stignore_before_folder_post_and_shares_only_with_paired_device(self) -> None:
        vault = self.make_vault("Notes/Primary")
        # Pre-existing user .stignore with a negation rule must stay below the 3 anchored lines.
        (vault / ".stignore").write_text("!important.md\n*.tmp\n", encoding="utf-8")
        # Unpaired device in Syncthing config AND in defaults/folder must NOT be added to groundwork-obsidian.
        self.state.devices[OTHER_DEVICE_ID] = {
            "deviceID": OTHER_DEVICE_ID,
            "name": "unpaired-box",
            "addresses": ["dynamic"],
            "allowedNetworks": [],
            "autoAcceptFolders": False,
            "introducer": False,
        }
        self.state.default_folder_devices = [{"deviceID": MY_DEVICE_ID}, {"deviceID": OTHER_DEVICE_ID}]

        self.assertEqual(self.invoke(["obsidian-vault", str(vault)])[0], 0)
        code, out, err = self.invoke(
            ["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"]
        )
        self.assertEqual(code, 0, err)
        self.assertNotIn(API_KEY, out + err)

        # Verify .stignore was already written BEFORE POST /rest/config/folders arrived.
        self.assertIsNotNone(self.state.stignore_on_obsidian_post)
        lines = self.state.stignore_on_obsidian_post.splitlines()
        self.assertEqual(lines[:3], list(sp.OBSIDIAN_STIGNORE_LINES))
        self.assertEqual(lines[3:], ["!important.md", "*.tmp"])

        # Verify device attributes (no autoAcceptFolders, no introducer, Tailscale addresses/networks).
        peer = self.state.devices[PEER_DEVICE_ID]
        self.assertEqual(peer["addresses"], ["tcp://mini.tail.ts.net:22000", "quic://mini.tail.ts.net:22000"])
        self.assertEqual(peer["allowedNetworks"], sp.TAILSCALE_ALLOWED_NETWORKS)
        self.assertFalse(peer["autoAcceptFolders"])
        self.assertFalse(peer["introducer"])

        # Verify groundwork-obsidian folder config.
        obs = self.state.folders[sp.FOLDER_OBSIDIAN]
        self.assertEqual(obs["label"], "Obsidian")
        self.assertEqual(obs["path"], os.path.realpath(str(vault)))
        self.assertEqual(obs["type"], "receiveonly")
        self.assertEqual(obs["versioning"], sp.TRASHCAN_VERSIONING)
        obs_dev_ids = {d["deviceID"] for d in obs["devices"]}
        self.assertIn(PEER_DEVICE_ID, obs_dev_ids)
        self.assertNotIn(OTHER_DEVICE_ID, obs_dev_ids)

        # Idempotent re-run performs zero mutations.
        self.state.requests.clear()
        code2, _out2, err2 = self.invoke(
            ["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"]
        )
        self.assertEqual(code2, 0, err2)
        mutations = [req for req in self.state.requests if req[0] in ("POST", "PUT", "PATCH")]
        self.assertEqual(mutations, [])

    def test_add_skips_when_vault_missing_and_never_creates_it(self) -> None:
        vault = self.make_vault("Notes/Vanishing")
        self.assertEqual(self.invoke(["obsidian-vault", str(vault)])[0], 0)
        shutil.rmtree(vault)

        code, out, err = self.invoke(
            ["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"]
        )
        self.assertEqual(code, 0, err)
        self.assertIn("Skipping groundwork-obsidian", out)
        self.assertIn("missing", out)
        self.assertFalse(vault.exists())
        self.assertNotIn(sp.FOLDER_OBSIDIAN, self.state.folders)
        self.assertIn(sp.FOLDER_SHARED, self.state.folders)
        self.assertIn(sp.FOLDER_FREETUBE, self.state.folders)

    def test_add_refuses_to_retarget_existing_obsidian_folder_at_different_path(self) -> None:
        vault1 = self.make_vault("Notes/VaultOne")
        vault2 = self.make_vault("Notes/VaultTwo")
        self.state.folders[sp.FOLDER_OBSIDIAN] = {
            "id": sp.FOLDER_OBSIDIAN,
            "label": "Obsidian",
            "path": os.path.realpath(str(vault1)),
            "type": "receiveonly",
            "devices": [{"deviceID": MY_DEVICE_ID}],
            "versioning": dict(sp.TRASHCAN_VERSIONING),
        }
        self.assertEqual(self.invoke(["obsidian-vault", str(vault2)])[0], 0)
        code, _out, err = self.invoke(
            ["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"]
        )
        self.assertEqual(code, 1)
        self.assertIn("refusing to retarget", err)
        self.assertEqual(self.state.folders[sp.FOLDER_OBSIDIAN]["path"], os.path.realpath(str(vault1)))

    def test_obsidian_promote_requires_confirmation_when_local_changes_exist(self) -> None:
        vault = self.make_vault("Notes/PromoteMe")
        self.assertEqual(self.invoke(["obsidian-vault", str(vault)])[0], 0)
        self.assertEqual(
            self.invoke(["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"])[0],
            0,
        )
        self.state.connections[PEER_DEVICE_ID] = {"connected": True}
        self.state.db_status[sp.FOLDER_OBSIDIAN] = {
            "state": "idle",
            "globalFiles": 0,
            "needTotalItems": 0,
            "pullErrors": 0,
        }
        self.state.db_completion[sp.FOLDER_OBSIDIAN] = {"completion": 100}
        self.state.local_changed[sp.FOLDER_OBSIDIAN] = [
            {"name": "Welcome.md", "deleted": False},
            {"name": "LocalOnlyDeleted.md", "deleted": True},
        ]
        self.state.db_files[(sp.FOLDER_OBSIDIAN, "Welcome.md")] = {
            "global": {"name": "Welcome.md", "deleted": False, "invalid": True}
        }
        self.state.db_files[(sp.FOLDER_OBSIDIAN, "LocalOnlyDeleted.md")] = {"global": {"name": ""}}

        # Non-TTY refuses to promote when changes exist.
        code, out, err = self.invoke(["obsidian-promote"], tty=False)
        self.assertEqual(code, 1)
        self.assertIn("Welcome.md", out)
        self.assertNotIn("LocalOnlyDeleted.md", out)
        self.assertIn("No interactive terminal", err)
        self.assertEqual(self.state.folders[sp.FOLDER_OBSIDIAN]["type"], "receiveonly")

        # Answering "no" on TTY keeps receiveonly.
        code, _out, _err = self.invoke(["obsidian-promote"], tty=True, stdin_text="no\n")
        self.assertEqual(code, 1)
        self.assertEqual(self.state.folders[sp.FOLDER_OBSIDIAN]["type"], "receiveonly")

        # Answering "yes" promotes via PATCH only.
        code, out, err = self.invoke(["obsidian-promote"], tty=True, stdin_text="yes\n")
        self.assertEqual(code, 0, err)
        self.assertIn("Promoted groundwork-obsidian to sendreceive", out)
        self.assertEqual(self.state.folders[sp.FOLDER_OBSIDIAN]["type"], "sendreceive")

        # Re-running when already sendreceive exits 0 with no mutation.
        self.state.requests.clear()
        code, out, err = self.invoke(["obsidian-promote"])
        self.assertEqual(code, 0, err)
        self.assertIn("already sendreceive", out)
        self.assertEqual([r for r in self.state.requests if r[0] == "PATCH"], [])

    def test_apply_obsidian_never_adds_folder_and_repairs_versioning_and_stignore(self) -> None:
        vault = self.make_vault("Notes/ApplyVault")
        self.assertEqual(self.invoke(["obsidian-vault", str(vault)])[0], 0)

        # Before pairing: apply-obsidian never adds the folder.
        code, out, err = self.invoke(["apply-obsidian"])
        self.assertEqual(code, 0, err)
        self.assertIn("not paired yet", out)
        self.assertNotIn(sp.FOLDER_OBSIDIAN, self.state.folders)

        # After pairing: if versioning or .stignore drifts, apply-obsidian repairs only those.
        self.assertEqual(
            self.invoke(["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"])[0],
            0,
        )
        self.state.folders[sp.FOLDER_OBSIDIAN]["versioning"] = {"type": "", "params": {}}
        (vault / ".stignore").write_text("/.obsidian/workspace.json\nuser-rule\n", encoding="utf-8")

        self.state.requests.clear()
        code, out, err = self.invoke(["apply-obsidian"])
        self.assertEqual(code, 0, err)
        self.assertIn("converged", out)
        patches = [r for r in self.state.requests if r[0] == "PATCH"]
        self.assertEqual(len(patches), 1)
        self.assertEqual(patches[0][2], {"versioning": sp.TRASHCAN_VERSIONING})
        self.assertEqual(self.state.folders[sp.FOLDER_OBSIDIAN]["type"], "receiveonly")
        st_lines = (vault / ".stignore").read_text(encoding="utf-8").splitlines()
        for req_line in sp.OBSIDIAN_STIGNORE_LINES:
            self.assertIn(req_line, st_lines[:3])
        self.assertIn("user-rule", st_lines)

    def test_status_and_doctor_report_folder_state_read_only(self) -> None:
        vault = self.make_vault("Notes/StatusVault")
        self.assertEqual(self.invoke(["obsidian-vault", str(vault)])[0], 0)
        self.assertEqual(
            self.invoke(["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"])[0],
            0,
        )
        self.state.requests.clear()
        code, out, err = self.invoke(["status"])
        self.assertEqual(code, 0, err)
        self.assertIn("groundwork-obsidian", out)
        self.assertIn("type=receiveonly", out)
        self.assertIn("trashcan (cleanoutDays=0)", out)
        self.assertNotIn(API_KEY, out + err)
        mutations = [r for r in self.state.requests if r[0] in ("POST", "PUT", "PATCH")]
        self.assertEqual(mutations, [])

        # Doctor --syncthing invokes status read-only in a real subprocess,
        # isolated from host port 8384 via a test-only sitecustomize redirect.
        site_dir = self.root / "py-site"
        site_dir.mkdir(exist_ok=True)
        (site_dir / "sitecustomize.py").write_text(
            "import http.client\n"
            "_orig_init = http.client.HTTPConnection.__init__\n"
            "def _patched_init(self, host, port=None, *args, **kwargs):\n"
            "    if host == '127.0.0.1' and port == 8384:\n"
            f"        port = {self.server.port}\n"
            "    return _orig_init(self, host, port, *args, **kwargs)\n"
            "http.client.HTTPConnection.__init__ = _patched_init\n",
            encoding="utf-8",
        )
        doc_env = dict(os.environ)
        doc_env["PYTHONPATH"] = f"{site_dir}{os.pathsep}{doc_env.get('PYTHONPATH', '')}".rstrip(os.pathsep)
        self.state.requests.clear()
        doc = subprocess.run(
            ["/bin/bash", str(DOCTOR), "--syncthing"],
            text=True,
            capture_output=True,
            env=doc_env,
            check=False,
        )
        self.assertEqual(doc.returncode, 0, doc.stderr)
        self.assertIn("== Syncthing ==", doc.stdout)
        self.assertIn("saved Obsidian vault:", doc.stdout)
        self.assertIn("folder groundwork-obsidian:", doc.stdout)
        self.assertIn("type=receiveonly", doc.stdout)
        self.assertIn("trashcan (cleanoutDays=0)", doc.stdout)
        self.assertEqual([r for r in self.state.requests if r[0] in ("POST", "PUT", "PATCH")], [])

    def test_stignore_rejects_modifier_negations_and_include_before_required_lines(self) -> None:
        for prefix in ("(?i)!/.obsidian/workspace.json", "(?d)!/.obsidian/**", "#include extra-ignores"):
            with self.subTest(prefix=prefix):
                vault = self.make_vault(f"Notes/IgnoreCase-{abs(hash(prefix))}")
                (vault / ".stignore").write_text(
                    prefix + "\n" + "\n".join(sp.OBSIDIAN_STIGNORE_LINES) + "\n",
                    encoding="utf-8",
                )
                ok, missing = sp.inspect_stignore(str(vault))
                self.assertFalse(ok)
                self.assertEqual(missing, list(sp.OBSIDIAN_STIGNORE_LINES))
                changed = sp.ensure_stignore(str(vault))
                self.assertTrue(changed)
                lines = (vault / ".stignore").read_text(encoding="utf-8").splitlines()
                self.assertEqual(lines[:3], list(sp.OBSIDIAN_STIGNORE_LINES))
                self.assertEqual(lines[3], prefix)

    def test_apply_obsidian_fails_closed_on_version_floor_and_gui_override(self) -> None:
        vault = self.make_vault("Notes/VersionGate")
        self.assertEqual(self.invoke(["obsidian-vault", str(vault)])[0], 0)

        self.install_fake_syncthing("v2.1.1")
        code, _out, err = self.invoke(["apply-obsidian"])
        self.assertEqual(code, 1)
        self.assertIn("2.1.2", err)

        self.install_fake_syncthing("v2.1.7")
        self.state.version = "v2.1.1"
        code, _out, err = self.invoke(["apply-obsidian"])
        self.assertEqual(code, 1)
        self.assertIn("2.1.2", err)

        self.state.version = "v2.1.7"
        with patch.dict(os.environ, {"STGUIADDRESS": "0.0.0.0:8384"}):
            code, _out, err = self.invoke(["apply-obsidian"])
        self.assertEqual(code, 1)
        self.assertIn("STGUIADDRESS", err)

    def test_obsidian_promote_fails_closed_when_status_counters_missing(self) -> None:
        vault = self.make_vault("Notes/MissingCounters")
        self.assertEqual(self.invoke(["obsidian-vault", str(vault)])[0], 0)
        self.assertEqual(
            self.invoke(["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"])[0],
            0,
        )
        self.state.connections[PEER_DEVICE_ID] = {"connected": True}
        self.state.db_completion[sp.FOLDER_OBSIDIAN] = {"completion": 100}
        self.state.db_status[sp.FOLDER_OBSIDIAN] = {"state": "idle"}

        code, _out, err = self.invoke(["obsidian-promote"])
        self.assertEqual(code, 1)
        self.assertIn("needTotalItems", err)
        self.assertEqual(self.state.folders[sp.FOLDER_OBSIDIAN]["type"], "receiveonly")

    def test_status_reports_daemon_version_gui_address_and_drifted_versioning(self) -> None:
        vault = self.make_vault("Notes/StatusDrift")
        self.assertEqual(self.invoke(["obsidian-vault", str(vault)])[0], 0)
        self.assertEqual(
            self.invoke(["add", "--device-id", PEER_DEVICE_ID, "--name", "mini", "--magicdns", "mini.tail.ts.net"])[0],
            0,
        )
        self.state.version = "v2.1.1"
        self.state.gui_address = "0.0.0.0:8384"
        self.state.folders[sp.FOLDER_OBSIDIAN]["versioning"] = {"type": "", "params": {}}

        code, out, err = self.invoke(["status"])
        self.assertEqual(code, 0, err)
        self.assertIn("FAIL  running Syncthing daemon 2.1.1", out)
        self.assertIn("FAIL  running Syncthing GUI address", out)
        self.assertIn("warn  folder groundwork-obsidian versioning is not trashcan", out)


class SyncthingRenderTests(unittest.TestCase):
    def test_brewfile_and_apply_hook_render_per_platform(self) -> None:
        chezmoi = shutil.which("chezmoi")
        if chezmoi is None:
            self.fail("chezmoi is required to prove Brewfile and hook rendering")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = os.environ.copy()
            env.update(
                {
                    "HOME": str(root / "home"),
                    "XDG_CONFIG_HOME": str(root / "config"),
                    "XDG_CACHE_HOME": str(root / "cache"),
                    "XDG_DATA_HOME": str(root / "data"),
                    "XDG_STATE_HOME": str(root / "state"),
                }
            )
            empty = root / "empty.toml"
            empty.write_text("", encoding="utf-8")
            dest = root / "dest"
            dest.mkdir()

            def render(template_path: Path, data: dict[str, object]) -> str:
                res = subprocess.run(
                    [
                        chezmoi,
                        "--config",
                        str(empty),
                        "--source",
                        str(REPO / "home"),
                        "--destination",
                        str(dest),
                        "--override-data",
                        json.dumps(data),
                        "execute-template",
                    ],
                    input=template_path.read_text(encoding="utf-8"),
                    text=True,
                    capture_output=True,
                    env=env,
                    cwd=REPO,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                return res.stdout

            darwin = {"headless": False, "chezmoi": {"os": "darwin", "arch": "arm64", "osRelease": {}}}
            linux = {"headless": False, "chezmoi": {"os": "linux", "arch": "amd64", "osRelease": {"ID": "ubuntu"}, "kernel": {"osrelease": "6.8.0-generic"}}}
            wsl = {"headless": False, "chezmoi": {"os": "linux", "arch": "amd64", "osRelease": {"ID": "ubuntu"}, "kernel": {"osrelease": "5.15.153.1-microsoft-standard-WSL2"}}}

            self.assertIn('brew "syncthing"', render(BREWFILE, darwin))
            self.assertIn('brew "syncthing"', render(BREWFILE, linux))
            self.assertNotIn('brew "syncthing"', render(BREWFILE, wsl))

            for data, expected in ((darwin, True), (linux, True), (wsl, False)):
                rendered = render(HOOK, data)
                script = root / "hook.sh"
                script.write_text(rendered, encoding="utf-8")
                self.assertIn("\nset -euo pipefail\n", rendered)
                syntax = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
                self.assertEqual(syntax.returncode, 0, syntax.stderr)
                exec_res = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, check=False)
                self.assertEqual(exec_res.returncode, 0, exec_res.stderr)
                self.assertEqual("apply-obsidian" in rendered, expected)


if __name__ == "__main__":
    unittest.main()

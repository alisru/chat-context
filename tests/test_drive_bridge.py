"""Unit tests for ctx.drive_bridge and its MCP tool integration."""
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from ctx import drive_bridge
from ctx.db import connect, init_db
from ctx.mcp_server import CORE_TOOLS, _check_tier_permission, get_scoped_tools


def _ok(stdout: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["rclone"], returncode=0, stdout=stdout, stderr="")


def _err(stderr: str = "boom") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["rclone"], returncode=1, stdout="", stderr=stderr)


class TestDriveBridge(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.allowed = self.root / "allowed"
        self.allowed.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "bridge_test.sqlite"
        init_db(self.db_path)
        self.con = connect(self.db_path)

        self.bridge_cfg = {
            "enabled": True,
            "default_remote": "gdrive_a",
            "max_file_mb": 25,
            "allowed_extensions": [".zip", ".png", ".jpg"],
            "remotes": {
                "gdrive_a": {
                    "folder_name": "ChatContext_Bridge",
                    "root_folder_id": "ROOT_A_123",
                    "subfolders": {"inbox": "inbox", "outbox": "outbox", "images": "images"},
                },
                "gdrive_b": {
                    "folder_name": "ChatContext_Bridge",
                    "root_folder_id": "ROOT_B_456",
                    "subfolders": {"inbox": "inbox", "outbox": "outbox", "images": "images"},
                },
            },
        }

    def tearDown(self):
        self.con.close()
        self.td.cleanup()

    def test_setup_bridge_folders_creates_buckets_and_persists_root_id(self):
        seen_cmds: list[list[str]] = []
        saved: dict = {}

        def fake_runner(cmd, timeout=60):
            seen_cmds.append(cmd)
            if "lsjson" in cmd:
                return _ok(json.dumps([{"Name": "ChatContext_Bridge", "ID": "FOUND_ID_999", "IsDir": True}]))
            return _ok()

        full_cfg = {"drive_bridge": {"enabled": False, "remotes": {}}}
        res = drive_bridge.setup_bridge_folders(
            remote="gdrive_new",
            folder_name="ChatContext_Bridge",
            set_default=True,
            cfg=full_cfg,
            save_fn=lambda c: saved.update(c),
            runner=fake_runner,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["root_folder_id"], "FOUND_ID_999")
        self.assertEqual(len(res["created"]), 3)
        self.assertTrue(any("mkdir" in c and "gdrive_new:ChatContext_Bridge/inbox" in c for c in seen_cmds))
        self.assertEqual(saved["drive_bridge"]["default_remote"], "gdrive_new")
        self.assertEqual(saved["drive_bridge"]["remotes"]["gdrive_new"]["root_folder_id"], "FOUND_ID_999")

    def test_account_email_trimming_and_flexible_remote_resolution(self):
        from ctx.sync_setup_helper import trim_gmail_label

        self.assertEqual(trim_gmail_label("alice.smith@gmail.com"), "alice.smith")
        self.assertEqual(trim_gmail_label("ALICE@GMAIL.COM"), "ALICE")
        self.assertEqual(trim_gmail_label("bob@company.org"), "bob@company.org")

        cfg = {
            "default_remote": "drive2",
            "remotes": {
                "drive2": {
                    "alias": "work_bot",
                    "account_email": "alice.smith@gmail.com",
                    "account_label": "alice.smith",
                    "folder_name": "ChatContext_Bridge",
                }
            },
        }
        for query in ("drive2", "DRIVE2", "work_bot", "alice.smith@gmail.com", "alice.smith"):
            name, rcfg, err = drive_bridge._resolve_remote(cfg, query)
            self.assertEqual(err, "", f"Failed for {query!r}")
            self.assertEqual(name, "drive2")
            self.assertIsNotNone(rcfg)

        rem_res = drive_bridge.list_bridge_remotes(
            cfg={"enabled": True, "default_remote": "drive2", "remotes": cfg["remotes"]},
            runner=lambda cmd, timeout=15: _ok("drive2:\ndrive3:\n"),
            account_lookup=lambda: {
                "drive2": {"email": "alice.smith@gmail.com", "label": "alice.smith", "display_name": "Alice"},
                "drive3": {"email": "second@gmail.com", "label": "second", "display_name": "Second"},
            },
        )
        self.assertTrue(rem_res["ok"])
        self.assertEqual(rem_res["configured_remotes"][0]["account_label"], "alice.smith")
        self.assertEqual(rem_res["unconfigured_rclone_details"][0]["account_label"], "second")

    def test_list_bridge_remotes_and_files(self):
        def fake_remotes_runner(cmd, timeout=15):
            if "listremotes" in cmd:
                return _ok("gdrive_a:\ngdrive_b:\ngdrive_extra:\n")
            return _ok()

        rem_res = drive_bridge.list_bridge_remotes(cfg=self.bridge_cfg, runner=fake_remotes_runner)
        self.assertTrue(rem_res["ok"])
        self.assertEqual(len(rem_res["configured_remotes"]), 2)
        self.assertEqual(rem_res["unconfigured_rclone_remotes"], ["gdrive_extra"])

        def fake_ls_runner(cmd, timeout=60):
            self.assertIn("--drive-root-folder-id", cmd)
            self.assertIn("ROOT_A_123", cmd)
            return _ok(json.dumps([
                {"Name": "bundle.zip", "Size": 1024, "ModTime": "2026-12-20T00:00:00Z", "ID": "FILE_1", "IsDir": False},
                {"Name": "subfolder", "Size": -1, "ID": "DIR_1", "IsDir": True},
            ]))

        ls_res = drive_bridge.list_bridge_files(remote="gdrive_a", bucket="inbox", cfg=self.bridge_cfg, runner=fake_ls_runner)
        self.assertTrue(ls_res["ok"])
        self.assertEqual(ls_res["count"], 1)
        self.assertEqual(ls_res["files"][0]["drive_url"], "https://drive.google.com/file/d/FILE_1/view")

    def test_push_to_drive_checks_allowed_roots_extensions_and_zip_folder(self):
        outside = self.root / "secret.zip"
        outside.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

        res_outside = drive_bridge.push_to_drive(
            local_path=str(outside),
            remote="gdrive_a",
            cfg=self.bridge_cfg,
            allowed_roots=[self.allowed],
            runner=lambda cmd, timeout=60: _ok(),
        )
        self.assertFalse(res_outside["ok"])
        self.assertIn("allowed_folders", res_outside["error"])

        bad_ext = self.allowed / "notes.exe"
        bad_ext.write_bytes(b"MZ")
        res_ext = drive_bridge.push_to_drive(
            local_path=str(bad_ext),
            remote="gdrive_a",
            cfg=self.bridge_cfg,
            allowed_roots=[self.allowed],
            runner=lambda cmd, timeout=60: _ok(),
        )
        self.assertFalse(res_ext["ok"])
        self.assertIn("not allowed", res_ext["error"])

        proj_dir = self.allowed / "demo_proj"
        proj_dir.mkdir()
        (proj_dir / "hello.txt").write_text("hi", encoding="utf-8")

        def fake_push(cmd, timeout=60):
            if "copyto" in cmd:
                # Verify generated temp zip actually exists and is valid
                src_zip = Path(cmd[-2])
                self.assertTrue(src_zip.exists())
                with zipfile.ZipFile(src_zip, "r") as zf:
                    self.assertIn("hello.txt", zf.namelist())
                return _ok()
            if "lsjson" in cmd:
                return _ok(json.dumps([{"Name": "demo_proj.zip", "ID": "ZIP_ID_7"}]))
            return _ok()

        res_dir = drive_bridge.push_to_drive(
            local_path=str(proj_dir),
            remote="gdrive_a",
            bucket="outbox",
            zip_folder=True,
            cfg=self.bridge_cfg,
            allowed_roots=[self.allowed],
            runner=fake_push,
        )
        self.assertTrue(res_dir["ok"], res_dir)
        self.assertEqual(res_dir["filename"], "demo_proj.zip")
        self.assertEqual(res_dir["drive_id"], "ZIP_ID_7")

    def test_pull_from_drive_image_and_zip_validation(self):
        # 1. Pull an image into data/mcp_uploads/
        def fake_pull_png(cmd, timeout=60):
            dest = Path(cmd[-1])
            dest.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")
            return _ok()

        res_img = drive_bridge.pull_from_drive(
            remote="gdrive_a",
            filename="chart.png",
            bucket="images",
            project_name="DemoProj",
            con=self.con,
            root_dir=self.root,
            cfg=self.bridge_cfg,
            runner=fake_pull_png,
        )
        self.assertTrue(res_img["ok"], res_img)
        self.assertFalse(res_img["registered_zip"])
        self.assertTrue(Path(res_img["local_path"]).exists())

        # 2. Pull a valid ZIP and register via upload_zip_artifact
        def fake_pull_zip(cmd, timeout=60):
            dest = Path(cmd[-1])
            with zipfile.ZipFile(dest, "w") as zf:
                zf.writestr("readme.md", "# Hello from Drive")
            return _ok()

        res_zip = drive_bridge.pull_from_drive(
            remote="gdrive_a",
            filename="pack.zip",
            bucket="inbox",
            project_name="DemoProj",
            con=self.con,
            root_dir=self.root,
            cfg=self.bridge_cfg,
            runner=fake_pull_zip,
        )
        self.assertTrue(res_zip["ok"], res_zip)
        self.assertTrue(res_zip["registered_zip"])

        # 3. Pull a zip-slip archive -> must be blocked
        def fake_pull_evil_zip(cmd, timeout=60):
            dest = Path(cmd[-1])
            with zipfile.ZipFile(dest, "w") as zf:
                zf.writestr("../escape.txt", "nope")
            return _ok()

        res_evil = drive_bridge.pull_from_drive(
            remote="gdrive_a",
            filename="evil.zip",
            bucket="inbox",
            project_name="DemoProj",
            con=self.con,
            root_dir=self.root,
            cfg=self.bridge_cfg,
            runner=fake_pull_evil_zip,
        )
        self.assertFalse(res_evil["ok"])
        self.assertIn("zip-slip", res_evil["error"].lower())

    def test_transfer_between_drives_uses_per_remote_root_ids_and_cleans_temp(self):
        cmds: list[list[str]] = []

        def fake_xfer(cmd, timeout=60):
            cmds.append(cmd)
            if "copyto" in cmd and cmd[-2].startswith("gdrive_a:"):
                # Download step
                Path(cmd[-1]).write_bytes(b"zip-bytes")
                return _ok()
            if "copyto" in cmd and cmd[-1].startswith("gdrive_b:"):
                # Upload step
                self.assertTrue(Path(cmd[-2]).exists())
                return _ok()
            if "lsjson" in cmd:
                return _ok(json.dumps([{"Name": "release.zip", "ID": "DEST_ID_42"}]))
            return _ok()

        res = drive_bridge.transfer_between_drives(
            from_remote="gdrive_a",
            to_remote="gdrive_b",
            filename="release.zip",
            from_bucket="outbox",
            to_bucket="inbox",
            root_dir=self.root,
            cfg=self.bridge_cfg,
            runner=fake_xfer,
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["drive_id"], "DEST_ID_42")
        self.assertIn("ROOT_A_123", cmds[0])
        self.assertIn("ROOT_B_456", cmds[1])
        # Temp dir should be cleaned up
        tmp_root = self.root / "data" / "tmp_bridge"
        self.assertEqual(list(tmp_root.iterdir()), [])

    def test_delete_and_filename_traversal_guards(self):
        for bad in ("../evil.zip", "sub/file.zip", "a\\b.zip", "-flag.zip", ""):
            res = drive_bridge.delete_bridge_file(
                remote="gdrive_a",
                filename=bad,
                bucket="outbox",
                cfg=self.bridge_cfg,
                runner=lambda cmd, timeout=60: _ok(),
            )
            self.assertFalse(res["ok"], f"Should reject {bad!r}")

        res_ok = drive_bridge.delete_bridge_file(
            remote="gdrive_a",
            filename="old.zip",
            bucket="outbox",
            cfg=self.bridge_cfg,
            runner=lambda cmd, timeout=60: _ok(),
        )
        self.assertTrue(res_ok["ok"])
        self.assertTrue(res_ok["deleted"])

    def test_mcp_tool_schema_and_tier_permissions(self):
        core_names = {t["name"] for t in CORE_TOOLS}
        self.assertIn("drive_bridge", core_names)

        files_names = {t["name"] for t in get_scoped_tools("files")}
        chats_names = {t["name"] for t in get_scoped_tools("chats")}
        self.assertIn("drive_bridge", files_names)
        self.assertNotIn("drive_bridge", chats_names)

        ok_files, _ = _check_tier_permission("files", "drive_bridge", {"mode": "list_remotes"})
        ok_chats, _ = _check_tier_permission("chats", "drive_bridge", {"mode": "list_remotes"})
        ok_canvases, _ = _check_tier_permission("canvases", "drive_bridge", {"mode": "list_remotes"})
        self.assertTrue(ok_files)
        self.assertFalse(ok_chats)
        self.assertFalse(ok_canvases)

    def test_rest_api_drive_bridge_endpoints(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from ctx import server

        orig_overrides = server.app.dependency_overrides.copy()
        server.app.dependency_overrides[server.get_con] = lambda: self.con
        try:
            client = TestClient(server.app)

            with patch("ctx.drive_bridge.list_bridge_remotes", return_value={"ok": True, "configured_remotes": []}) as m_rem:
                r = client.get("/api/drive-bridge/remotes")
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.json()["ok"])
                m_rem.assert_called_once()

            with patch("ctx.drive_bridge.setup_bridge_folders", return_value={"ok": True, "remote": "gdrive_a"}) as m_setup:
                r = client.post("/api/drive-bridge/setup-folders", json={"remote": "gdrive_a", "set_default": True})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()["remote"], "gdrive_a")
                m_setup.assert_called_once_with(
                    remote="gdrive_a",
                    folder_name=drive_bridge.DEFAULT_BRIDGE_FOLDER,
                    root_folder_id="",
                    set_default=True,
                )

            with patch("ctx.drive_bridge.list_bridge_files", return_value={"ok": True, "count": 0, "files": []}) as m_files:
                r = client.get("/api/drive-bridge/files?remote=gdrive_a&bucket=outbox")
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.json()["ok"])
                m_files.assert_called_once_with(remote="gdrive_a", bucket="outbox")

            with patch("ctx.drive_bridge.push_to_drive", return_value={"ok": True, "filename": "a.zip"}) as m_push:
                r = client.post("/api/drive-bridge/push", json={"local_path": "x.zip", "remote": "gdrive_a", "zip_folder": False})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()["filename"], "a.zip")
                m_push.assert_called_once()

            with patch("ctx.drive_bridge.pull_from_drive", return_value={"ok": True, "filename": "b.zip", "registered_zip": True}) as m_pull:
                r = client.post("/api/drive-bridge/pull", json={"remote": "gdrive_a", "filename": "b.zip", "bucket": "inbox"})
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.json()["registered_zip"])
                m_pull.assert_called_once()

            with patch("ctx.drive_bridge.transfer_between_drives", return_value={"ok": True, "filename": "c.zip"}) as m_xfer:
                r = client.post("/api/drive-bridge/transfer", json={"from_remote": "gdrive_a", "to_remote": "gdrive_b", "filename": "c.zip"})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()["filename"], "c.zip")
                m_xfer.assert_called_once()

            with patch("ctx.drive_bridge.delete_bridge_file", return_value={"ok": True, "deleted": True}) as m_del:
                r = client.post("/api/drive-bridge/delete", json={"remote": "gdrive_a", "filename": "c.zip", "bucket": "outbox"})
                self.assertEqual(r.status_code, 200)
                self.assertTrue(r.json()["deleted"])
                m_del.assert_called_once_with(remote="gdrive_a", filename="c.zip", bucket="outbox")
        finally:
            server.app.dependency_overrides = orig_overrides


if __name__ == "__main__":
    unittest.main()

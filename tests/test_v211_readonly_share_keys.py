import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from ctx import server, share_keys
from ctx.db import connect, init_db
from ctx.mcp_server import handle_readonly_jsonrpc


class TestReadOnlyShareKeys(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.db_path = self.root / "ro_test.sqlite"
        self.keys_path = self.root / "share_keys.json"
        init_db(self.db_path)
        self.con = connect(self.db_path)

        # Seed two canvases in default workspace: one allowed, one private
        self.con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("chat-1", "gemini", "VFT Architecture", "2026-12-15T00:00:00Z", "2026-12-15T01:00:00Z", 2, "default"),
        )
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("cv_public", "chat-1", "Public VFT Spec", "# Public Spec\nSafe to share.", "markdown", "E:\\Private\\secret_dir\\spec.md", "default", "2026-12-15T01:00:00Z"),
        )
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("cv_secret", "chat-1", "Private Notes", "# Private\nDo not leak.", "markdown", "E:\\Private\\secret.md", "default", "2026-12-15T01:05:00Z"),
        )
        self.con.commit()

        self._orig_keys_path = share_keys.SHARE_KEYS_PATH
        share_keys.SHARE_KEYS_PATH = self.keys_path
        self._orig_overrides = server.app.dependency_overrides.copy()
        server.app.dependency_overrides[server.get_con] = lambda: self.con
        self.client = TestClient(server.app)

    def tearDown(self):
        share_keys.SHARE_KEYS_PATH = self._orig_keys_path
        server.app.dependency_overrides = self._orig_overrides
        self.con.close()
        self.td.cleanup()

    def test_scoped_canvas_key_enforces_strict_readonly_mcp_and_rest(self):
        # Create key scoped ONLY to canvases + specific canvas_id = cv_public
        key = share_keys.create_share_key(
            label="Alex Canvases Only",
            scopes=["canvases"],
            canvas_ids=["cv_public"],
            workspace="default",
            store_path=self.keys_path,
        )
        tok = key["token"]
        self.assertTrue(tok.startswith("ctx_ro_"))

        # 1. /mcp/readonly requires a valid share key
        r_no_key = self.client.get("/mcp/readonly")
        self.assertEqual(r_no_key.status_code, 401)

        # 2. /mcp/readonly tools/list ONLY advertises list_canvases + get_canvas + help
        r_list = self.client.post(
            f"/mcp/readonly?token={tok}",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        self.assertEqual(r_list.status_code, 200, r_list.text)
        tool_names = [t["name"] for t in r_list.json()["result"]["tools"]]
        self.assertEqual(sorted(tool_names), ["get_canvas", "help", "list_canvases"])

        # 3. Direct handle_readonly_jsonrpc with our test DB enforces canvas allowlist + strips file_path
        res_list = handle_readonly_jsonrpc(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_canvases", "arguments": {}}},
            key,
            con_override=self.con,
        )
        list_text = res_list["result"]["content"][0]["text"]
        self.assertIn("cv_public", list_text)
        self.assertNotIn("cv_secret", list_text)
        self.assertNotIn("secret_dir", list_text)

        # 4. Reading unscoped canvas via MCP is blocked
        res_secret = handle_readonly_jsonrpc(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_canvas", "arguments": {"canvas_id": "cv_secret"}}},
            key,
            con_override=self.con,
        )
        self.assertTrue(res_secret["result"].get("isError"))

        # 5. Any write/upload tool call via MCP is strictly rejected with -32003
        for forbidden_tool in ("save_memory_note", "import_canvases_folder", "upload_zip_artifact", "save_skill_to_library", "organize_items"):
            r_forb = self.client.post(
                f"/mcp/readonly?token={tok}",
                json={
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {"name": forbidden_tool, "arguments": {}},
                },
            )
            self.assertEqual(r_forb.status_code, 200)
            self.assertEqual(r_forb.json()["error"]["code"], -32003)

        # 6. Public REST API: canvases works for cv_public, 404 for cv_secret, 403 for chats
        r_pub_list = self.client.get(f"/api/public/canvases?token={tok}")
        self.assertEqual(r_pub_list.status_code, 200)
        ids = [c["id"] for c in r_pub_list.json()["canvases"]]
        self.assertEqual(ids, ["cv_public"])
        self.assertNotIn("file_path", r_pub_list.json()["canvases"][0])

        r_pub_ok = self.client.get(f"/api/public/canvases/cv_public?token={tok}")
        self.assertEqual(r_pub_ok.status_code, 200)
        self.assertIn("Safe to share.", r_pub_ok.json()["content"])
        self.assertNotIn("file_path", r_pub_ok.json())

        r_pub_secret = self.client.get(f"/api/public/canvases/cv_secret?token={tok}")
        self.assertEqual(r_pub_secret.status_code, 404)

        r_pub_chats = self.client.get(f"/api/public/chats?token={tok}")
        self.assertEqual(r_pub_chats.status_code, 403)

        # 7. Read-only key is strictly blocked from admin/write endpoints via Bearer header
        r_admin = self.client.get("/api/share-keys", headers={"Authorization": f"Bearer {tok}"})
        self.assertEqual(r_admin.status_code, 403)
        r_import = self.client.post(
            "/api/import/archive",
            headers={"Authorization": f"Bearer {tok}"},
            json={"path": "C:\\temp"},
        )
        self.assertEqual(r_import.status_code, 403)

        # 8. Revoking the key immediately blocks all access (401)
        self.assertTrue(share_keys.revoke_share_key(key["id"], store_path=self.keys_path))
        r_revoked = self.client.get(f"/api/public/canvases?token={tok}")
        self.assertEqual(r_revoked.status_code, 401)
        r_revoked_mcp = self.client.post(
            f"/mcp/readonly?token={tok}",
            json={"jsonrpc": "2.0", "id": 10, "method": "tools/list"},
        )
        self.assertEqual(r_revoked_mcp.status_code, 401)

    def test_env_var_isolates_share_keys_path(self):
        import os

        env_store = self.root / "env_isolated_share_keys.json"
        with patch.dict(os.environ, {"CHAT_CONTEXT_SHARE_KEYS_PATH": str(env_store)}):
            rec = share_keys.create_share_key(label="Env Isolated Key", scopes=["canvases"])
            self.assertTrue(env_store.exists())
            self.assertFalse(self.keys_path.exists())
            listed = share_keys.list_share_keys()
            self.assertEqual([k["id"] for k in listed], [rec["id"]])
            verified = share_keys.verify_share_key(rec["token"])
            self.assertIsNotNone(verified)
            self.assertEqual(verified["label"], "Env Isolated Key")

    def test_scoped_chat_memory_and_picker_options(self):
        self.con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("chat-2", "claude", "Private Thread", "2026-12-16T00:00:00Z", "2026-12-16T01:00:00Z", 1, "default"),
        )
        self.con.execute(
            "INSERT INTO memory_notes (id, title, content, category, status, workspace, created, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (101, "Public Note", "Allowed memory", "general", "active", "default", "2026-12-16T01:00:00Z", "2026-12-16T01:00:00Z"),
        )
        self.con.execute(
            "INSERT INTO memory_notes (id, title, content, category, status, workspace, created, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (102, "Secret Note", "Hidden memory", "general", "active", "default", "2026-12-16T01:05:00Z", "2026-12-16T01:05:00Z"),
        )
        self.con.commit()

        # Picker options endpoint returns selectable canvases, chats, and memory notes
        r_opts = self.client.get("/api/share-keys/picker-options?workspace=default")
        self.assertEqual(r_opts.status_code, 200, r_opts.text)
        opts = r_opts.json()
        self.assertTrue(opts["ok"])
        self.assertIn("chat-1", {c["id"] for c in opts["chats"]})
        self.assertIn(101, {m["id"] for m in opts["memory"]})

        # Create a key scoped specifically to chat-1 and memory note 101
        key = share_keys.create_share_key(
            label="Scoped Chat + Memory",
            scopes=["chats", "memory"],
            chat_ids=["chat-1"],
            memory_ids=[101],
            workspace="default",
            store_path=self.keys_path,
        )
        tok = key["token"]

        r_chats = self.client.get(f"/api/public/chats?token={tok}")
        self.assertEqual(r_chats.status_code, 200)
        self.assertEqual([c["id"] for c in r_chats.json()["chats"]], ["chat-1"])

        self.assertEqual(self.client.get(f"/api/public/chats/chat-1?token={tok}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/public/chats/chat-2?token={tok}").status_code, 404)

        r_mem = self.client.get(f"/api/public/memory?token={tok}")
        self.assertEqual(r_mem.status_code, 200)
        self.assertEqual([n["id"] for n in r_mem.json()["notes"]], [101])


if __name__ == "__main__":
    unittest.main()

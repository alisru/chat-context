import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient


class TestLocalAppHarness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test_harness.sqlite"
        self._orig_db = os.environ.get("CHAT_CONTEXT_DB")
        self._orig_share = os.environ.get("CHAT_CONTEXT_SHARE_KEYS_PATH")
        os.environ["CHAT_CONTEXT_DB"] = str(self.db_path)
        os.environ["CHAT_CONTEXT_SHARE_KEYS_PATH"] = str(Path(self._tmp.name) / "share_keys.json")

        from ctx import db as db_mod
        db_mod.DB_PATH = self.db_path
        db_mod.init_db(self.db_path)

        from ctx import server as srv_mod
        self.client = TestClient(srv_mod.app)

    def tearDown(self):
        if self._orig_db is None:
            os.environ.pop("CHAT_CONTEXT_DB", None)
        else:
            os.environ["CHAT_CONTEXT_DB"] = self._orig_db
        if self._orig_share is None:
            os.environ.pop("CHAT_CONTEXT_SHARE_KEYS_PATH", None)
        else:
            os.environ["CHAT_CONTEXT_SHARE_KEYS_PATH"] = self._orig_share
        self._tmp.cleanup()

    def test_mcp_save_canvas_html_and_live_serve(self):
        from ctx.mcp_server import handle_jsonrpc

        html_app = "<!doctype html><html><body><h1>Hello Harness</h1><script>console.log(1)</script></body></html>"
        resp = handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "canvases",
                "arguments": {
                    "mode": "save",
                    "title": "Demo Calculator.html",
                    "content": html_app,
                },
            },
        })
        self.assertNotIn("error", resp)
        import json
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["created"])
        self.assertEqual(payload["type"], "html")
        cid = payload["canvas_id"]
        self.assertIn(f"/app/{cid}", payload["local_url"])
        self.assertIn(f"/app/{cid}/raw", payload["raw_url"])

        # Launcher page & API
        r_apps = self.client.get("/apps")
        self.assertEqual(r_apps.status_code, 200)
        self.assertIn("Local App &amp; Canvas Harness", r_apps.text)

        r_list = self.client.get("/api/apps?type=html")
        self.assertEqual(r_list.status_code, 200)
        ids = [it["id"] for it in r_list.json()["items"]]
        self.assertIn(cid, ids)

        # Harness view
        r_view = self.client.get(f"/app/{cid}")
        self.assertEqual(r_view.status_code, 200)
        self.assertIn("Demo Calculator.html", r_view.text)
        self.assertIn(f"/app/{cid}/raw", r_view.text)

        # Direct raw HTML serving with real MIME type
        r_raw = self.client.get(f"/app/{cid}/raw")
        self.assertEqual(r_raw.status_code, 200)
        self.assertIn("text/html", r_raw.headers.get("content-type", ""))
        self.assertEqual(r_raw.text, html_app)

        # Lightweight live-reload meta endpoint
        r_meta = self.client.get(f"/api/app/{cid}/meta")
        self.assertEqual(r_meta.status_code, 200)
        self.assertEqual(r_meta.json()["content_hash"], payload["content_hash"])

    def test_patch_canvas_node_updates_live_hash(self):
        from ctx.mcp_server import handle_jsonrpc
        import json

        md = "# Spec\n\n## Intro\nOld intro line.\n\n## Details\nKeep this.\n"
        r1 = handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "save_canvas",
                "arguments": {"title": "Spec.md", "content": md},
            },
        })
        p1 = json.loads(r1["result"]["content"][0]["text"])
        cid = p1["canvas_id"]
        h1 = p1["content_hash"]

        # Patch only the Intro section
        r2 = handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "patch_canvas_node",
                "arguments": {
                    "canvas_id": cid,
                    "node_title": "Intro",
                    "new_content": "## Intro\nUpdated live via MCP!",
                    "mode": "replace",
                },
            },
        })
        p2 = json.loads(r2["result"]["content"][0]["text"])
        self.assertTrue(p2["ok"])
        self.assertIn(f"/app/{cid}", p2["local_url"])

        r_meta = self.client.get(f"/api/app/{cid}/meta")
        self.assertEqual(r_meta.status_code, 200)
        self.assertNotEqual(r_meta.json()["content_hash"], h1)

        r_raw = self.client.get(f"/app/{cid}/raw")
        self.assertIn("text/markdown", r_raw.headers.get("content-type", ""))
        self.assertIn("Updated live via MCP!", r_raw.text)
        self.assertIn("Keep this.", r_raw.text)

    def test_scoped_readonly_share_key_access_control(self):
        from ctx.share_keys import create_share_key

        # Save two hosted apps
        a = self.client.post("/api/apps/save", json={
            "title": "Public App.html",
            "content": "<!doctype html><html><body>Public OK</body></html>",
        }).json()
        b = self.client.post("/api/apps/save", json={
            "title": "Private App.html",
            "content": "<!doctype html><html><body>Top Secret</body></html>",
        }).json()

        cid_a = a["canvas_id"]
        cid_b = b["canvas_id"]

        key = create_share_key(
            label="Only App A",
            scopes=["canvases"],
            canvas_ids=[cid_a],
        )
        tok = key["token"]

        # Allowed canvas works via harness, raw, and meta
        self.assertEqual(self.client.get(f"/app/{cid_a}?token={tok}").status_code, 200)
        r_raw_a = self.client.get(f"/app/{cid_a}/raw?token={tok}")
        self.assertEqual(r_raw_a.status_code, 200)
        self.assertIn("Public OK", r_raw_a.text)
        r_meta_a = self.client.get(f"/api/app/{cid_a}/meta?token={tok}")
        self.assertEqual(r_meta_a.status_code, 200)
        self.assertTrue(r_meta_a.json()["readonly"])

        # Unscoped private canvas is blocked
        self.assertEqual(self.client.get(f"/app/{cid_b}?token={tok}").status_code, 404)
        self.assertEqual(self.client.get(f"/app/{cid_b}/raw?token={tok}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/app/{cid_b}/meta?token={tok}").status_code, 404)

        # Write endpoint is rejected with 403 for read-only key
        r_write = self.client.post(
            "/api/apps/save",
            headers={"Authorization": f"Bearer {tok}"},
            json={"title": "Hacked.html", "content": "<b>no</b>"},
        )
        self.assertEqual(r_write.status_code, 403)



    def test_control_panel_status_and_live_activity_tracking(self):
        r_page = self.client.get("/control-panel")
        self.assertEqual(r_page.status_code, 200)
        self.assertIn("Chat Context Control Panel", r_page.text)
        self.assertIn("Auto-Follow AI Edits", r_page.text)

        saved = self.client.post("/api/apps/save", json={
            "title": "Live Widget.html",
            "content": "<!doctype html><html><body><h2>Widget</h2></body></html>",
        }).json()
        cid = saved["canvas_id"]

        r_status = self.client.get("/api/control-panel/status")
        self.assertEqual(r_status.status_code, 200)
        data = r_status.json()
        self.assertTrue(data["ok"])
        self.assertIsNotNone(data["active_event"])
        self.assertEqual(data["active_event"]["canvas_id"], cid)
        self.assertGreaterEqual(data["counts"]["canvases"], 1)



    def test_native_process_controller_helpers(self):
        from ctx.control_panel import ProcessController, read_configured_ngrok_domain
        logs = []
        # Use an unused high port so server_state reports 'stopped'
        ctrl = ProcessController(port=18999, root_dir=Path(self._tmp.name), on_log=logs.append)
        st = ctrl.server_state()
        self.assertEqual(st["state"], "stopped")
        self.assertFalse(st["port_up"])

        # Configured ngrok domain file parsing
        data_dir = Path(self._tmp.name) / "data"
        data_dir.mkdir(exist_ok=True)
        (data_dir / "ngrok_url.txt").write_text("https://my-demo.ngrok-free.dev/\n", encoding="utf-8")
        self.assertEqual(read_configured_ngrok_domain(Path(self._tmp.name)), "my-demo.ngrok-free.dev")


    def test_canvas_versioning_and_open_viewer_dedup(self):
        # 1. Save v1 and v2 of a canvas
        r1 = self.client.post("/api/apps/save", json={
            "title": "Versioned App.html",
            "content": "<h1>Version One</h1>",
        })
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        cid = d1["canvas_id"]
        self.assertEqual(d1.get("version_num"), 1)

        r2 = self.client.post("/api/apps/save", json={
            "canvas_id": cid,
            "title": "Versioned App.html",
            "content": "<h1>Version Two</h1>",
        })
        self.assertEqual(r2.status_code, 200)
        d2 = r2.json()
        self.assertEqual(d2.get("version_num"), 2)

        # 2. List versions
        rv = self.client.get(f"/api/app/{cid}/versions")
        self.assertEqual(rv.status_code, 200)
        vers = rv.json()["versions"]
        self.assertGreaterEqual(len(vers), 2)
        self.assertEqual(vers[0]["version_num"], 2)

        # 3. Non-destructive restore of v1 creates v3 with v1 content
        r_rest = self.client.post(f"/api/app/{cid}/restore/1")
        self.assertEqual(r_rest.status_code, 200)
        d_rest = r_rest.json()
        self.assertTrue(d_rest["ok"])
        self.assertEqual(d_rest["restored_from"], 1)
        self.assertEqual(d_rest["version_num"], 3)
        raw_after = self.client.get(f"/app/{cid}/raw").text
        self.assertIn("Version One", raw_after)

        # 4. Opening /app/{cid} registers an active viewer heartbeat so control-panel sees it
        r_view = self.client.get(f"/app/{cid}")
        self.assertEqual(r_view.status_code, 200)
        self.assertIn('id="ver-select"', r_view.text)

        st = self.client.get("/api/control-panel/status").json()
        self.assertIn(cid, st.get("open_viewers", []))
        self.assertIn("recent_chats", st)

    def test_open_folder_materializes_db_only_canvas(self):
        from unittest.mock import patch

        r = self.client.post("/api/apps/save", json={
            "title": "DB Only Spec.md",
            "content": "# Hello\n\nStored only in SQLite.\n",
        })
        self.assertEqual(r.status_code, 200)
        cid = r.json()["canvas_id"]

        with patch("subprocess.Popen") as mock_popen:
            ro = self.client.post(f"/api/app/{cid}/open-folder", json={})
        self.assertEqual(ro.status_code, 200)
        data = ro.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["is_file"])
        self.assertTrue(data["exported"])
        self.assertEqual(data["source"], "exported")
        exported_path = Path(data["path"])
        self.assertTrue(exported_path.is_file())
        self.assertEqual(exported_path.suffix, ".md")
        self.assertEqual(exported_path.read_text(encoding="utf-8"), "# Hello\n\nStored only in SQLite.\n")
        mock_popen.assert_called_once()


if __name__ == "__main__":
    unittest.main()

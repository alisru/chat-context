import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from ctx import config, db, mcp_server, server


class TestV281FilesAndBackfill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "test_chats.sqlite"
        self.orig_db_path = db.DB_PATH
        self.orig_cfg_path = config.CONFIG_PATH
        db.DB_PATH = self.db_path
        config.CONFIG_PATH = self.root / "config.json"
        db.init_db(self.db_path)

    def tearDown(self):
        db.DB_PATH = self.orig_db_path
        config.CONFIG_PATH = self.orig_cfg_path
        self.tmp.cleanup()

    def test_recorded_ids_endpoint_fast_and_filters_empty(self):
        con = db.connect(self.db_path)
        con.execute(
            "INSERT INTO chats(id, source, title, started, updated, n_msgs, url) VALUES(?,?,?,?,?,?,?)",
            ("gemini-abc123def", "gemini", "Alpha Chat", "2026-12-01", "2026-12-01", 4, "https://gemini.google.com/app/abc123def"),
        )
        con.execute(
            "INSERT INTO chats(id, source, title, started, updated, n_msgs, url) VALUES(?,?,?,?,?,?,?)",
            ("gemini-empty000", "gemini", "Empty Stub", "2026-12-01", "2026-12-01", 0, "https://gemini.google.com/app/empty000"),
        )
        con.commit()
        con.close()

        client = TestClient(server.app)
        resp = client.get("/api/chats/recorded-ids")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertIn("gemini-abc123def", data["ids"])
        self.assertIn("abc123def", data["ids"])
        self.assertNotIn("gemini-empty000", data["ids"])
        self.assertIn("alpha chat", data["titles"])

    def test_served_files_stored_and_returned_in_continue_chat(self):
        con = db.connect(self.db_path)
        con.execute(
            "INSERT INTO chats(id, source, title, started, updated, n_msgs, served_files_json) VALUES(?,?,?,?,?,?,?)",
            (
                "gemini-zipchat1",
                "gemini",
                "Zip Handover Chat",
                "2026-12-01T00:00:00Z",
                "2026-12-01T01:00:00Z",
                2,
                json.dumps([{"filename": "chat_context_v2.8.0_release.zip", "type": "ZIP"}]),
            ),
        )
        con.execute(
            "INSERT INTO messages(chat_id, idx, role, ts, text) VALUES(?,?,?,?,?)",
            ("gemini-zipchat1", 0, "user", "2026-12-01T00:00:00Z", "Please build the release zip."),
        )
        con.execute(
            "INSERT INTO messages(chat_id, idx, role, ts, text) VALUES(?,?,?,?,?)",
            ("gemini-zipchat1", 1, "assistant", "2026-12-01T00:01:00Z", "Done, attached chat_context_v2.8.0_release.zip."),
        )
        con.commit()
        con.close()

        res = mcp_server._call_tool("continue_chat", {"chat_name": "gemini-zipchat1"})
        self.assertIn("served_files", res)
        self.assertEqual(res["served_files"][0]["filename"], "chat_context_v2.8.0_release.zip")

    def test_allowed_folders_list_and_read_zip_and_traversal_block(self):
        allowed = self.root / "downloads"
        allowed.mkdir()
        (allowed / "notes.txt").write_text("line0\nline1\nline2\n", encoding="utf-8")
        zpath = allowed / "bundle.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("src/hello.py", "print('hello')\nprint('world')\n")

        outside = self.root / "secret.txt"
        outside.write_text("top-secret", encoding="utf-8")

        config.save_config({"allowed_folders": [str(allowed)]})

        listed = mcp_server._call_tool("canvases", {"mode": "list_files"})
        names = [Path(f["path"]).name for f in listed["files"]]
        self.assertIn("notes.txt", names)
        self.assertIn("bundle.zip", names)

        # Read zip listing
        zlist = mcp_server._call_tool("canvases", {"mode": "read_file", "path": "bundle.zip"})
        self.assertEqual(zlist["type"], "zip")
        self.assertEqual(zlist["entries"][0]["name"], "src/hello.py")

        # Read entry inside zip
        zread = mcp_server._call_tool("canvases", {"mode": "read_file", "path": "bundle.zip", "zip_entry": "src/hello.py", "offset": 1, "limit": 1})
        self.assertEqual(zread["content"], "print('world')")

        # Block path traversal outside allowed_folders
        blocked = mcp_server._call_tool("canvases", {"mode": "read_file", "path": str(outside)})
        self.assertIn("error", blocked)
        blocked_rel = mcp_server._call_tool("canvases", {"mode": "read_file", "path": "../secret.txt"})
        self.assertIn("error", blocked_rel)

    def test_extension_ui_has_pill_popup_and_cancel_button(self):
        ext_dir = Path(__file__).resolve().parent.parent / "extension" / "chrome_extension"
        content_js = (ext_dir / "content.js").read_text(encoding="utf-8")
        for token in [
            "ctx-files-btn",
            "ctx-files-popup",
            "ctx-files-pills",
            "discoverServedFiles",
            "ctx-backfill-cancel-btn",
            "cancelBackfill",
            "recordedTitleSet",
        ]:
            self.assertIn(token, content_js)



    def test_chat_artifacts_endpoint_and_card_enrichment(self):
        con = db.connect(self.db_path)
        con.execute(
            "INSERT INTO chats(id, source, title, started, updated, n_msgs, served_files_json) VALUES(?,?,?,?,?,?,?)",
            (
                "gemini-art123",
                "gemini",
                "Artifact Chat",
                "2026-12-01",
                "2026-12-01",
                3,
                json.dumps([{"filename": "build.zip", "type": "ZIP"}]),
            ),
        )
        con.execute(
            "INSERT INTO canvases(id, chat_id, title, type, content, updated) VALUES(?,?,?,?,?,?)",
            ("cv-1", "gemini-art123", "Spec Canvas", "markdown", "# Spec", "2026-12-01"),
        )
        con.commit()
        con.close()

        client = TestClient(server.app)
        resp = client.get("/api/chat/art123/artifacts")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["chat_id"], "gemini-art123")
        self.assertEqual(data["served_files"][0]["filename"], "build.zip")
        self.assertEqual(data["canvases"][0]["title"], "Spec Canvas")

        items = [{"chat_id": "gemini-art123", "title": "Artifact Chat"}]
        con = db.connect(self.db_path)
        server._attach_chat_artifacts_summary(con, items)
        con.close()
        self.assertEqual(items[0]["served_files"][0]["filename"], "build.zip")
        self.assertEqual(items[0]["canvas_titles"], ["Spec Canvas"])

    def test_extension_has_scroll_to_locate_and_card_badges(self):
        ext_dir = Path(__file__).resolve().parent.parent / "extension" / "chrome_extension"
        content_js = (ext_dir / "content.js").read_text(encoding="utf-8")
        for token in [
            "scrollToLocateServedFile",
            "ctx-files-scan-btn",
            "ctx-files-canvases",
            "loadActiveChatArtifacts",
            "cardFilesBadge",
            "cardCanvasesBadge",
        ]:
            self.assertIn(token, content_js)



    def test_save_served_files_endpoint_and_local_cache(self):
        con = db.connect(self.db_path)
        con.execute(
            "INSERT INTO chats(id, source, title, started, updated, n_msgs, url) VALUES(?,?,?,?,?,?,?)",
            ("gemini-save99", "gemini", "Save Test", "2026-12-01", "2026-12-01", 2, "https://gemini.google.com/app/save99"),
        )
        con.commit()
        con.close()

        client = TestClient(server.app)
        resp = client.post("/api/chat/gemini-save99/served-files", json={"served_files": [{"filename": "a.zip", "type": "ZIP"}]})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["saved"], 1)

        resp2 = client.post("/api/chat/gemini-save99/served-files", json={"served_files": [{"filename": "b.zip", "type": "ZIP"}]})
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.json()["saved"], 2)

        art = client.get("/api/chat/save99/artifacts").json()
        self.assertEqual([f["filename"] for f in art["served_files"]], ["a.zip", "b.zip"])

        ext_dir = Path(__file__).resolve().parent.parent / "extension" / "chrome_extension"
        content_js = (ext_dir / "content.js").read_text(encoding="utf-8")
        self.assertIn("SERVED_FILES_LS_KEY", content_js)
        self.assertIn("SAVE_CHAT_ARTIFACTS", content_js)



    def test_canvas_full_insert_link_and_clean_preview(self):
        ext_dir = Path(__file__).resolve().parent.parent / "extension" / "chrome_extension"
        content_js = (ext_dir / "content.js").read_text(encoding="utf-8")
        bg_js = (ext_dir / "background.js").read_text(encoding="utf-8")
        for token in ["GET_CANVAS_FULL", "decodeHtmlEntities", "cleanCanvasPreview", "Insert Full", "🔗 Link"]:
            self.assertIn(token, content_js)
        self.assertIn("GET_CANVAS_FULL", bg_js)



    def test_smart_canvas_preview_and_inline_viewer(self):
        # HTML with meta description uses meta description
        html_meta = '<!doctype html><html><head><meta name="description" content="Interactive 3D field simulator."><style>:root{--x:1;}</style></head><body><h1>Hi</h1></body></html>'
        p1 = server._extract_smart_canvas_preview(html_meta, "code", "sim", "", [], "")
        self.assertEqual(p1, "Interactive 3D field simulator.")

        # CSS-only head without prose returns empty instead of :root boilerplate
        css_only = '/* Peek Explorer */ :root { --w-date: 140px; --bg: #fff; }'
        p2 = server._extract_smart_canvas_preview(css_only, "code", "peek explorer", "", [], "")
        self.assertEqual(p2, "")

        ext_dir = Path(__file__).resolve().parent.parent / "extension" / "chrome_extension"
        content_js = (ext_dir / "content.js").read_text(encoding="utf-8")
        for token in ["openInlineCanvasViewer", "ctx-canvas-viewer", "ctx-cv-iframe", "ctx-cv-mode", "✨ Summary"]:
            self.assertIn(token, content_js)



    def test_v287_tailwind_strip_gdrive_and_topics_related_sort(self):
        tw = '<span class="flex h-8 w-8 items-center justify-center rounded-lg bg-gradient'
        self.assertEqual(server._extract_smart_canvas_preview(tw, "code", "app", "", [], ""), "")

        gd = "Google Workspace Artifact (document) Drive ID: 1r4yjp URL: https://docs.google.com/document/d/1r4yjp"
        self.assertEqual(server._extract_smart_canvas_preview(gd, "gdrive_link", "doc", "", [], ""), "")

        ext_dir = Path(__file__).resolve().parent.parent / "extension" / "chrome_extension"
        content_js = (ext_dir / "content.js").read_text(encoding="utf-8")
        self.assertIn("data-sort': 'related'", content_js)
        self.assertIn("relatedScoreByChatId", content_js)
        self.assertNotIn("getElementById('ctx-content')", content_js)


if __name__ == "__main__":
    unittest.main()

import unittest
from ctx.server import _extract_smart_canvas_preview


class TestCanvasPreviewV289(unittest.TestCase):
    def test_html_without_summary_returns_empty(self):
        html = """```html
<!DOCTYPE html>
<html><head><style>:root { --bg: #000; }</style></head>
<body><span class="flex h-8 w-8 items-center justify-center rounded-lg bg-gradient">Hi</span></body></html>
```"""
        self.assertEqual(_extract_smart_canvas_preview(html, "code", "app", "", [], ""), "")

    def test_html_with_meta_description_returns_summary(self):
        html = """<!DOCTYPE html><html><head><meta name="description" content="Interactive local memory dashboard"></head><body><div>hi</div></body></html>"""
        self.assertEqual(
            _extract_smart_canvas_preview(html, "html", "dash", "", [], ""),
            "Interactive local memory dashboard",
        )

    def test_html_with_summary_comment_returns_summary(self):
        html = """<!-- summary: Visualizes 3D field vectors cleanly -->
<div>app</div>"""
        self.assertEqual(
            _extract_smart_canvas_preview(html, "html", "vis", "", [], ""),
            "Visualizes 3D field vectors cleanly",
        )

    def test_gdrive_link_returns_empty(self):
        gd = "Google Workspace Artifact (document) Drive ID: 1abc URL: https://docs.google.com/document/d/1abc"
        self.assertEqual(_extract_smart_canvas_preview(gd, "gdrive_link", "doc", "", [], ""), "")

    def test_markdown_strips_syntax(self):
        md = "# Heading\n**Subject:** Pauline Hanson\n\nSome *clean* prose with `code`."
        out = _extract_smart_canvas_preview(md, "markdown", "other", "", [], "")
        self.assertNotIn("**", out)
        self.assertNotIn("#", out)
        self.assertIn("Subject: Pauline Hanson", out)



    def test_canvas_detail_includes_chat_url(self):
        import sqlite3
        from ctx.server import canvas_detail
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.execute("CREATE TABLE chats (id TEXT PRIMARY KEY, title TEXT, url TEXT, source TEXT)")
        con.execute("CREATE TABLE canvases (id TEXT PRIMARY KEY, chat_id TEXT, title TEXT, content TEXT, type TEXT, file_path TEXT, updated TEXT)")
        con.execute("INSERT INTO chats VALUES ('c1', 'My Test Chat', 'https://gemini.google.com/app/abc', 'gemini')")
        con.execute("INSERT INTO canvases VALUES ('cv1', 'c1', 'My Canvas', '# Hello', 'markdown', '', '2026-12-13')")
        res = canvas_detail("cv1", con=con)
        self.assertEqual(res["chat_id"], "c1")
        self.assertEqual(res["chat_title"], "My Test Chat")
        self.assertEqual(res["chat_url"], "https://gemini.google.com/app/abc")



    def test_resolve_html_fence_and_remediate(self):
        import sqlite3, tempfile
        from pathlib import Path
        from ctx.ingest import resolve_canvas_extension_and_content, remediate_legacy_canvas_extensions

        ext, ctype, body = resolve_canvas_extension_and_content(
            "7-Plane Studio", "code", "```html\n<!DOCTYPE html>\n<html></html>\n```"
        )
        self.assertEqual(ext, ".html")
        self.assertEqual(ctype, "html")
        self.assertTrue(body.startswith("<!DOCTYPE html>"))

        ext_py, ctype_py, body_py = resolve_canvas_extension_and_content(
            "helper.py", "code", "```python\nprint('hi')\n```"
        )
        self.assertEqual(ext_py, ".py")
        self.assertEqual(ctype_py, "code")
        self.assertEqual(body_py, "print('hi')")

        ext_md, _, _ = resolve_canvas_extension_and_content(
            "Notes", "markdown", "# Heading\n\nSome text\n\n```python\nx = 1\n```\n\nMore text"
        )
        self.assertEqual(ext_md, ".md")

        with tempfile.TemporaryDirectory() as td:
            old_f = Path(td) / "studio.md"
            old_f.write_text("```html\n<!DOCTYPE html><html><body>OK</body></html>\n```", encoding="utf-8")
            con = sqlite3.connect(":memory:")
            con.row_factory = sqlite3.Row
            con.execute("CREATE TABLE canvases (id TEXT PRIMARY KEY, chat_id TEXT, title TEXT, content TEXT, type TEXT, file_path TEXT, updated TEXT)")
            con.execute("INSERT INTO canvases VALUES ('cv1', 'c1', 'Studio', ?, 'code', ?, '2026-12-13')", (old_f.read_text(), str(old_f)))
            res = remediate_legacy_canvas_extensions(con)
            self.assertEqual(res["remediated"], 1)
            new_f = Path(td) / "studio.html"
            self.assertTrue(new_f.exists())
            self.assertFalse(old_f.exists())
            self.assertEqual(new_f.read_text(), "<!DOCTYPE html><html><body>OK</body></html>")



    def test_scribe_ingest_and_delete(self):
        import tempfile
        from pathlib import Path
        from pathlib import Path
        from ctx import db
        from ctx.server import api_scribe_ingest, api_scribe_delete

        with tempfile.TemporaryDirectory() as td:
            con = db.connect(Path(td) / "test.db")
            db.init_db(Path(td) / "test.db")
            res1 = api_scribe_ingest({
                "id": "d1",
                "site": "reddit.com",
                "url": "https://www.reddit.com/r/technology/comments/abc/test/#t1",
                "context_title": "r/technology: AI Regulations",
                "text": "Local memory tools beat cloud-only silos for privacy and speed.",
                "status": "draft",
            }, con=con)
            self.assertTrue(res1["ok"])
            cid = res1["chat_id"]
            row = con.execute("SELECT title, source, url FROM chats WHERE id=?", (cid,)).fetchone()
            self.assertEqual(row["source"], "scribe")
            self.assertIn("reddit.com", row["title"])
            self.assertEqual(row["url"], "https://www.reddit.com/r/technology/comments/abc/test")

            # Updating same draft to posted updates in place without duplicating
            res2 = api_scribe_ingest({
                "id": "d1",
                "site": "reddit.com",
                "url": "https://www.reddit.com/r/technology/comments/abc/test/",
                "context_title": "r/technology: AI Regulations",
                "text": "Local memory tools beat cloud-only silos for privacy and speed!",
                "status": "posted",
            }, con=con)
            self.assertEqual(res2["entries"], 1)

            del_res = api_scribe_delete({"id": "d1"}, con=con)
            self.assertTrue(del_res["deleted"])
            con.close()



    def test_setup_status_returns_targets(self):
        from ctx.server import api_setup_status
        res = api_setup_status()
        self.assertIn("watcher_targets", res)
        self.assertIn("mcp_clients", res)
        self.assertIn("source_folders", res)
        names = {w["name"] for w in res["watcher_targets"]}
        self.assertTrue({"Antigravity", "Claude Code", "Codex CLI", "Gemini CLI", "Cursor", "Windsurf", "Cline", "Roo Code", "LM Studio"}.issubset(names))
        self.assertIn("mcpServers", res.get("manual_mcp_json", ""))



    def test_chat_returns_served_files_and_scribe_settings_roundtrip(self):
        import json as _json
        import tempfile
        from pathlib import Path
        from pathlib import Path
        from ctx.db import connect as connect_db, init_db
        from ctx.server import chat as api_chat, api_get_scribe_settings, api_save_scribe_settings
        import ctx.server as srv_mod

        with tempfile.TemporaryDirectory() as tmp:
            dbp = Path(tmp) / "test.sqlite"
            init_db(dbp)
            con = connect_db(dbp)
            con.execute(
                "INSERT INTO chats(id, source, title, started, updated, url, served_files_json) VALUES(?,?,?,?,?,?,?)",
                ("c1", "gemini", "Zip Test", "2026-12-13", "2026-12-13", "https://gemini.google.com/app/c1",
                 _json.dumps([{"filename": "bundle_v297.zip", "type": "ZIP"}])),
            )
            con.commit()
            res = api_chat("c1", con=con)
            self.assertEqual(len(res["served_files"]), 1)
            self.assertEqual(res["served_files"][0]["filename"], "bundle_v297.zip")

            orig_db_path = srv_mod.DB_PATH
            try:
                srv_mod.DB_PATH = dbp
                saved = api_save_scribe_settings({
                    "enabled": True,
                    "captureMode": "posted",
                    "minChars": 5,
                    "ignoredDomains": "mail.google.com, Example.COM",
                })
                self.assertTrue(saved["settings"]["enabled"])
                self.assertEqual(saved["settings"]["captureMode"], "posted")
                self.assertEqual(saved["settings"]["minChars"], 10)
                self.assertEqual(saved["settings"]["ignoredDomains"], ["mail.google.com", "example.com"])
                loaded = api_get_scribe_settings(con=con)
                self.assertTrue(loaded["settings"]["enabled"])
            finally:
                srv_mod.DB_PATH = orig_db_path
            con.close()



    def test_fs_browse_endpoint(self):
        import tempfile
        from pathlib import Path
        from ctx.server import api_fs_browse
        from fastapi import HTTPException

        roots_res = api_fs_browse("")
        self.assertTrue(roots_res["ok"])
        self.assertTrue(len(roots_res["dirs"]) >= 1)

        with tempfile.TemporaryDirectory() as td:
            sub_a = Path(td) / "alpha"
            sub_b = Path(td) / "beta"
            hidden = Path(td) / ".hidden_dir"
            sub_a.mkdir()
            sub_b.mkdir()
            hidden.mkdir()
            (Path(td) / "note.md").write_text("hi", encoding="utf-8")

            res = api_fs_browse(td)
            self.assertTrue(res["ok"])
            names = [d["name"] for d in res["dirs"]]
            self.assertEqual(names, ["alpha", "beta"])

            with self.assertRaises(HTTPException):
                api_fs_browse(str(Path(td) / "does_not_exist_12345"))

if __name__ == "__main__":
    unittest.main()

import json
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ctx import config, db, ingest, mcp_server, self_dev, server, share_keys


class TestSecurityAndReadFileFixes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.orig_db_path = db.DB_PATH
        self.orig_cfg_path = config.CONFIG_PATH
        self.orig_share_env = os.environ.get("CHAT_CONTEXT_SHARE_KEYS_PATH")
        self.orig_sd_env = os.environ.get("CHAT_CONTEXT_SELF_DEV_CONFIG")

        self.db_path = self.root / "test_sec.sqlite"
        db.DB_PATH = self.db_path
        config.CONFIG_PATH = self.root / "config.json"
        os.environ["CHAT_CONTEXT_SHARE_KEYS_PATH"] = str(self.root / "share_keys.json")
        os.environ["CHAT_CONTEXT_SELF_DEV_CONFIG"] = str(self.root / "self_dev_config.json")
        db.init_db(self.db_path)

        self.client = TestClient(server.app)

    def tearDown(self):
        db.DB_PATH = self.orig_db_path
        config.CONFIG_PATH = self.orig_cfg_path
        if self.orig_share_env is None:
            os.environ.pop("CHAT_CONTEXT_SHARE_KEYS_PATH", None)
        else:
            os.environ["CHAT_CONTEXT_SHARE_KEYS_PATH"] = self.orig_share_env
        if self.orig_sd_env is None:
            os.environ.pop("CHAT_CONTEXT_SELF_DEV_CONFIG", None)
        else:
            os.environ["CHAT_CONTEXT_SELF_DEV_CONFIG"] = self.orig_sd_env
        self._tmp.cleanup()

    def test_raw_app_and_svg_media_send_sandbox_csp(self):
        from ctx.app_harness import save_hosted_canvas
        from ctx.media_store import ensure_media_schema, _data_dir

        con = db.connect(self.db_path)
        try:
            saved = save_hosted_canvas(
                con,
                title="SandboxDemo.html",
                content="<!doctype html><html><body><script>alert(1)</script></body></html>",
                artifact_type="html",
            )
            cid = saved["canvas_id"]

            ensure_media_schema(con)
            rel_svg = "test_sec_demo.svg"
            svg_fp = _data_dir() / rel_svg
            svg_fp.parent.mkdir(parents=True, exist_ok=True)
            svg_fp.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>")
            con.execute(
                "INSERT INTO media_assets(id, chat_id, role, source_url, mime_type, original_mime, ext, byte_size, sha256, rel_path, created) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("svg_sec_1", "c1", "assistant", "", "image/svg+xml", "image/svg+xml", ".svg", 75, "abc123", rel_svg, "2026-12-19T00:00:00Z"),
            )
            con.commit()
        finally:
            con.close()

        try:
            r_raw = self.client.get(f"/app/{cid}/raw")
            self.assertEqual(r_raw.status_code, 200)
            csp = r_raw.headers.get("content-security-policy", "")
            self.assertIn("sandbox", csp)
            self.assertNotIn("allow-same-origin", csp)

            r_svg = self.client.get("/api/media/svg_sec_1/file")
            self.assertEqual(r_svg.status_code, 200)
            self.assertEqual(r_svg.headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(r_svg.headers.get("content-security-policy"), "sandbox")
            self.assertIn("attachment", r_svg.headers.get("content-disposition", ""))
        finally:
            if svg_fp.exists():
                svg_fp.unlink()

    def test_share_link_does_not_reuse_multi_canvas_or_multi_scope_key(self):
        from ctx.app_harness import save_hosted_canvas

        con = db.connect(self.db_path)
        try:
            cid = save_hosted_canvas(con, title="One.html", content="<h1>One</h1>", artifact_type="html")["canvas_id"]
        finally:
            con.close()

        broad_key = share_keys.create_share_key(
            label="Broad Key",
            scopes=["canvases", "chats"],
            canvas_ids=[cid, "other_canvas"],
            store_path=Path(os.environ["CHAT_CONTEXT_SHARE_KEYS_PATH"]),
        )
        r = self.client.post(f"/api/app/{cid}/share-link")
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertFalse(data["reused"])
        self.assertNotIn(broad_key["token"], data["share_url"])

        # Second call reuses the newly created narrow single-canvas key
        r2 = self.client.post(f"/api/app/{cid}/share-link")
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["reused"])
        self.assertEqual(r2.json()["share_url"], data["share_url"])

    def test_import_archive_blocks_outside_allowed_folders_and_upload_strips_drive_letter(self):
        outside = self.root / "outside_dir"
        outside.mkdir()
        (outside / "note.txt").write_text("hello", encoding="utf-8")
        config.save_config({"allowed_folders": []})

        r_arch = self.client.post("/api/import/archive", json={"path": str(outside)})
        self.assertEqual(r_arch.status_code, 400)

        # Windows drive-letter filename must NOT escape temp dir
        escape_target = self.root / "escaped_pwn.txt"
        r_up = self.client.post(
            "/api/import/upload?workspace=default&semantic_split=false",
            files=[("files", (str(escape_target), b"pwned", "text/plain"))],
        )
        self.assertFalse(escape_target.exists(), "Upload wrote outside temporary directory!")
        self.assertIn(r_up.status_code, (200, 400))

    def test_read_file_supports_start_end_line_and_redact_secrets_stays_single_line(self):
        allowed = self.root / "proj"
        allowed.mkdir()
        sample = allowed / "demo.py"
        sample.write_text(
            "line1\nline2\n# comment mentioning ?token=\ncandidate_ro_tok = 'abc'\nline5\n",
            encoding="utf-8",
        )
        config.save_config({"allowed_folders": [str(allowed)]})

        res = mcp_server._call_tool(
            "canvases",
            {"mode": "read_file", "path": str(sample), "start_line": 3, "end_line": 4},
        )
        self.assertEqual(res["offset"], 2)
        self.assertEqual(res["returned_lines"], 2)
        self.assertEqual(res["total_lines"], 5)
        self.assertFalse(res["redacted"])
        self.assertIn("candidate_ro_tok = 'abc'", res["content"])
        self.assertEqual(res["sha256"], self_dev._sha256_text(sample.read_text(encoding="utf-8")))

        # Confirm ingest.redact_secrets does not cross newlines
        snippet = "# check ?token=\ncandidate_ro_tok = bearer_tok"
        self.assertEqual(ingest.redact_secrets(snippet), snippet)

    def test_mcp_git_mutating_modes_require_allow_local_write_and_writable_folder(self):
        allowed = self.root / "repo_ro"
        allowed.mkdir()
        config.save_config({"allowed_folders": [str(allowed)]})
        self_dev.save_self_dev_config(
            {"allow_local_write": False, "writable_folders": []},
            root_dir=self.root,
        )

        res_disabled = mcp_server._call_tool(
            "git",
            {"mode": "commit", "path": str(allowed), "message": "should fail"},
        )
        self.assertFalse(res_disabled["ok"])
        self.assertIn("disabled", res_disabled["error"].lower())

        self_dev.save_self_dev_config(
            {"allow_local_write": True, "writable_folders": [str(self.root / "other")]},
            root_dir=self.root,
        )
        res_outside = mcp_server._call_tool(
            "git",
            {"mode": "create_branch", "path": str(allowed), "name": "feat-test"},
        )
        self.assertFalse(res_outside["ok"])
        self.assertIn("writable_folders", res_outside["error"])

    def test_batch_read_files_and_batch_create_if_missing_and_setup_shortcuts_dry_run(self):
        proj = self.root / "batch_proj"
        (proj / "ui").mkdir(parents=True)
        f1 = proj / "a.py"
        f2 = proj / "b.py"
        ico = proj / "ui" / "icon.ico"
        f1.write_text("A1 = 1\nA2 = 2\nA3 = 3\n", encoding="utf-8")
        f2.write_text("B1 = 10\nB2 = 20\n", encoding="utf-8")
        ico.write_bytes(b"\x00\x00\x01\x00")

        config.save_config({"allowed_folders": [str(proj)]})
        self_dev.save_self_dev_config(
            {"allow_local_write": True, "auto_git_checkpoint": False, "writable_folders": [str(proj)]},
            root_dir=self.root,
        )

        # 1. Batch read via canvases(mode='read_file', items=[...])
        br = mcp_server._call_tool(
            "canvases",
            {
                "mode": "read_file",
                "items": [
                    {"path": str(f1), "start_line": 2, "end_line": 3},
                    {"path": str(f2), "start_line": 1, "end_line": 1},
                ],
            },
        )
        self.assertTrue(br.get("batch"))
        self.assertEqual(br["count"], 2)
        self.assertEqual(br["files"][0]["content"], "A2 = 2\nA3 = 3")
        self.assertEqual(br["files"][1]["content"], "B1 = 10")

        # 2. Batch patch with create_if_missing=True for a new file alongside an edit
        f3 = proj / "sub" / "new_mod.py"
        bp = self_dev.patch_local_files_batch(
            [
                {"path": str(f1), "old_text": "A2 = 2", "new_text": "A2 = 22"},
                {"path": str(f3), "create_if_missing": True, "new_text": "C1 = 300\n"},
            ],
            root_dir=self.root,
        )
        self.assertTrue(bp["ok"], bp)
        self.assertEqual(bp["count"], 2)
        self.assertIn("A2 = 22", f1.read_text(encoding="utf-8"))
        self.assertEqual(f3.read_text(encoding="utf-8"), "C1 = 300\n")

        # 3. setup_app_shortcuts dry-run validates allowlist, icon, and planned shortcuts
        sc = self_dev.setup_app_shortcuts(target_dir=proj, dry_run=True, root_dir=self.root)
        self.assertTrue(sc["ok"], sc)
        names = [s["name"] for s in sc["shortcuts"]]
        self.assertIn("Chat Context.lnk", names)
        self.assertIn("Chat Context Control Panel.lnk", names)

    def test_read_file_outline_and_consolidated_skills_routing(self):
        proj = self.root / "outline_proj"
        proj.mkdir()
        mod = proj / "sample.py"
        mod.write_text(
            "class Alpha:\n    def run(self):\n        return 1\n\ndef helper(x):\n    return x + 1\n",
            encoding="utf-8",
        )
        config.save_config({"allowed_folders": [str(proj)]})

        out = mcp_server._call_tool(
            "canvases",
            {"mode": "read_file", "items": [{"path": str(mod), "zoom": "outline"}]},
        )
        self.assertTrue(out.get("batch"))
        item = out["files"][0]
        self.assertTrue(item.get("outline"))
        sym_names = [s["name"] for s in item["symbols"]]
        self.assertIn("Alpha", sym_names)
        self.assertIn("Alpha.run", sym_names)
        self.assertIn("helper", sym_names)

        # Consolidated skills tool must route mode='list' instead of returning Unknown tool
        sk = mcp_server._call_tool("skills", {"mode": "list"})
        self.assertNotIn("error", sk)
        self.assertIsInstance(sk, dict)

        # grep_files supports max_per_file, files_only, and compact grouping
        g_files = mcp_server._call_tool(
            "canvases",
            {"mode": "grep_files", "path": str(proj), "query": "return", "files_only": True},
        )
        self.assertEqual(g_files["count"], 1)
        self.assertEqual(g_files["files"], [str(mod)])

        g_cap = mcp_server._call_tool(
            "canvases",
            {"mode": "grep_files", "path": str(proj), "query": "return", "max_per_file": 1, "compact": True},
        )
        self.assertEqual(g_cap["count"], 1)
        self.assertIn(str(mod), g_cap.get("grouped", {}))

        # list_files compact trims repeated root field while preserving default compatibility
        l_comp = mcp_server._call_tool("canvases", {"mode": "list_files", "path": str(proj), "compact": True})
        self.assertTrue(l_comp["files"])
        self.assertNotIn("root", l_comp["files"][0])
        self.assertNotIn("allowed_folders", l_comp)

    def test_auth_host_session_rate_limit_public_headers_and_media_containment(self):
        # 1. Invalid Host header on local request must be blocked (DNS rebinding guard)
        r_host = self.client.get("/api/status", headers={"Host": "evil.example.com"})
        self.assertEqual(r_host.status_code, 403)

        # 2. Cross-site Origin on local state-changing request must be blocked (CSRF guard)
        r_csrf = self.client.post(
            "/api/config",
            headers={"Origin": "https://evil.example.com"},
            json={"test": 1},
        )
        self.assertEqual(r_csrf.status_code, 403)

        # 3. /public must return hardened headers
        r_pub = self.client.get("/public")
        self.assertEqual(r_pub.status_code, 200)
        self.assertEqual(r_pub.headers.get("referrer-policy"), "no-referrer")
        self.assertEqual(r_pub.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r_pub.headers.get("x-frame-options"), "DENY")
        self.assertIn("frame-ancestors 'none'", r_pub.headers.get("content-security-policy", ""))

        # 4. /api/auth/unlock issues opaque ctx_sess_ cookie (not raw API_TOKEN) and rate limits failures
        with server._UNLOCK_FAIL_LOCK:
            server._UNLOCK_FAILS.clear()
        r_ok = self.client.post(
            "/api/auth/unlock",
            json={"token": server.API_TOKEN},
            follow_redirects=False,
        )
        self.assertEqual(r_ok.status_code, 303)
        sess_cookie = r_ok.cookies.get("ctx_session", "")
        self.assertTrue(sess_cookie.startswith("ctx_sess_"))
        self.assertNotEqual(sess_cookie, server.API_TOKEN)
        self.assertTrue(server._verify_session_token(sess_cookie))

        for i in range(server._UNLOCK_MAX_FAILS):
            rf = self.client.post("/api/auth/unlock", json={"token": f"wrong-{i}"})
            self.assertEqual(rf.status_code, 401)
        r_rl = self.client.post("/api/auth/unlock", json={"token": "wrong-extra"})
        self.assertEqual(r_rl.status_code, 429)
        with server._UNLOCK_FAIL_LOCK:
            server._UNLOCK_FAILS.clear()

        # 5. api_get_media_file blocks rel_path traversal outside _data_dir()
        from ctx.media_store import ensure_media_schema
        con = db.connect(self.db_path)
        try:
            ensure_media_schema(con)
            con.execute(
                "INSERT INTO media_assets(id, chat_id, source, rel_path, mime_type, ext, size_bytes, sha256, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                ("trav_1", "c1", "test", "../../outside_secret.txt", "text/plain", ".txt", 10, "deadbeef", "2026-12-19T00:00:00Z"),
            )
            con.commit()
        finally:
            con.close()
        r_trav = self.client.get("/api/media/trav_1/file")
        self.assertEqual(r_trav.status_code, 404)

        # 6. resolve_canvas_content skips binary (.zip) and sensitive filenames
        zp = self.root / "bundle.zip"
        zp.write_bytes(b"PK\x03\x04binary")
        self.assertEqual(db.resolve_canvas_content(str(zp), "manifest text"), "manifest text")
        tok_f = self.root / "api_token.txt"
        tok_f.write_text("TOP_SECRET", encoding="utf-8")
        self.assertEqual(db.resolve_canvas_content(str(tok_f), "safe db text"), "safe db text")

        # 7. share_keys delete removes pending buffered touches
        sk_path = Path(os.environ["CHAT_CONTEXT_SHARE_KEYS_PATH"])
        rec = share_keys.create_share_key(label="BufTest", scopes=["canvases"], store_path=sk_path)
        self.assertIsNotNone(share_keys.verify_share_key(rec["token"], store_path=sk_path, touch=True))
        self.assertTrue(share_keys.delete_share_key(rec["id"], store_path=sk_path))
        self.assertNotIn(rec["id"], share_keys._PENDING_TOUCHES.get(str(sk_path), {}))


if __name__ == "__main__":
    unittest.main()

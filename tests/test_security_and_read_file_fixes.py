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
                "INSERT INTO media_assets(id, chat_id, source, rel_path, mime_type, ext, size_bytes, sha256, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                ("svg_sec_1", "c1", "test", rel_svg, "image/svg+xml", ".svg", 75, "abc123", "2026-12-19T00:00:00Z"),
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

            r_svg = self.client.get("/api/media/svg_sec_1")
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


if __name__ == "__main__":
    unittest.main()

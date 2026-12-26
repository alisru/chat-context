"""Targeted tests for Wave 4 Chat Context token-efficiency fixes."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ctx import config, db, mcp_server, self_dev, server


class TestTokenDietWave4(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.orig_db_path = db.DB_PATH
        self.orig_cfg_path = config.CONFIG_PATH
        db.DB_PATH = self.root / "wave4.sqlite"
        config.CONFIG_PATH = self.root / "config.json"
        db.init_db(db.DB_PATH)
        self.proj = self.root / "proj"
        self.proj.mkdir()
        config.save_config({"allowed_folders": [str(self.proj)]})
        self_dev.save_self_dev_config(
            {"allow_local_write": True, "auto_git_checkpoint": False, "writable_folders": [str(self.proj)]},
            root_dir=self.root,
        )

    def tearDown(self) -> None:
        db.DB_PATH = self.orig_db_path
        config.CONFIG_PATH = self.orig_cfg_path
        self._tmp.cleanup()

    def test_grep_files_schema_defaults_match_runtime_and_include_sha256_and_block_lines(self) -> None:
        fp = self.proj / "sample.js"
        text = "\n".join(f"const line_{i} = {i};" for i in range(1, 21)) + "\n"
        fp.write_text(text, encoding="utf-8")
        expected_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()

        tool = next(t for t in mcp_server.CORE_TOOLS if t["name"] == "local_dev")
        props = tool["inputSchema"]["properties"]
        self.assertFalse(props["files_only"]["default"])
        self.assertTrue(props["compact"]["default"])
        self.assertEqual(props["limit"]["default"], 25)
        self.assertEqual(props["lines"]["default"], 40)

        res = mcp_server._call_tool(
            "local_dev",
            {"mode": "grep_files", "path": str(fp), "query": "line_10", "zoom": "block", "context": 2},
        )
        self.assertEqual(res["count"], 1)
        self.assertIn("grouped", res)
        self.assertNotIn("matches", res)
        self.assertEqual(res["file_sha256"][str(fp)], expected_sha)
        hit = res["grouped"][str(fp)][0]
        self.assertEqual(hit["start_line"], 8)
        self.assertEqual(hit["end_line"], 12)
        self.assertIn("const line_10 = 10;", hit["snippet"])

        res_ln = mcp_server._call_tool(
            "local_dev",
            {"mode": "grep_files", "path": str(fp), "query": "line_10", "zoom": "block", "context": 1, "options": {"line_numbers": True}},
        )
        hit_ln = res_ln["grouped"][str(fp)][0]
        self.assertIn("L9: const line_9 = 9;", hit_ln["snippet"])
        self.assertIn("L10: const line_10 = 10;", hit_ln["snippet"])

    def test_read_file_around_line_line_numbers_default_limit_and_html_outline(self) -> None:
        html_fp = self.proj / "app.html"
        lines = [
            "<!DOCTYPE html>",
            "<html>",
            "<body>",
            '<div id="toolbar"></div>',
            "<script>",
            "  function alphaHandler() {",
            "    return 1;",
            "  }",
            "  const betaHelper = () => {",
            "    return 2;",
            "  };",
            "</script>",
            "</body>",
            "</html>",
        ]
        html_fp.write_text("\n".join(lines) + "\n", encoding="utf-8")

        outline = mcp_server._call_tool("local_dev", {"mode": "read_file", "path": str(html_fp), "zoom": "outline"})
        names = [s["name"] for s in outline["symbols"]]
        self.assertIn("<div#toolbar>", names)
        self.assertIn("<script>", names)
        self.assertIn("function alphaHandler", names)
        self.assertIn("const betaHelper", names)
        self.assertTrue(all("end_line" in s and "node_id" not in s and "sha256" not in s for s in outline["symbols"]))

        outline_full = mcp_server._call_tool(
            "local_dev", {"mode": "read_file", "path": str(html_fp), "zoom": "outline", "compact": False}
        )
        self.assertTrue(all("end_line" in s and "node_id" in s and "sha256" in s for s in outline_full["symbols"]))

        # Default limit lowered to 80
        big_fp = self.proj / "big.txt"
        big_fp.write_text("\n".join(f"row {i}" for i in range(1, 151)) + "\n", encoding="utf-8")
        res_def = mcp_server._call_tool("local_dev", {"mode": "read_file", "path": str(big_fp)})
        self.assertEqual(res_def["returned_lines"], 80)
        self.assertTrue(res_def["has_more"])

        # around_line + context + line_numbers
        res_spot = mcp_server._call_tool(
            "local_dev",
            {"mode": "read_file", "path": str(big_fp), "around_line": 50, "context": 3, "line_numbers": True},
        )
        self.assertEqual(res_spot["offset"], 46)
        self.assertEqual(res_spot["returned_lines"], 7)
        self.assertIn("L47: row 47", res_spot["content"])
        self.assertIn("L53: row 53", res_spot["content"])

    def test_patch_file_line_range_hunks_and_compact_receipt(self) -> None:
        py_fp = self.proj / "mod.py"
        py_fp.write_text("a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n", encoding="utf-8")

        # Mismatched expect_prefix rejects cleanly before writing
        bad = self_dev.patch_local_file(
            path=str(py_fp),
            edits=[{"start_line": 2, "end_line": 2, "expect_prefix": "WRONG", "new_text": "b = 20"}],
            compact=True,
            root_dir=self.root,
        )
        self.assertFalse(bad["ok"])
        self.assertIn("expect_prefix mismatch", bad["error"])

        # Valid mixed old_text + anchor-guarded line-range hunks apply bottom-up with compact receipt
        ok = self_dev.patch_local_file(
            path=str(py_fp),
            edits=[
                {"old_text": "a = 1", "new_text": "a = 10"},
                {"start_line": 4, "end_line": 5, "expect_prefix": "d = 4", "new_text": "d = 40\ne = 50"},
            ],
            compact=True,
            root_dir=self.root,
        )
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["hunks"], 2)
        self.assertIn("sha256", ok)
        self.assertNotIn("backup_path", ok)
        self.assertNotIn("old_sha256", ok)
        self.assertNotIn("checkpoint", ok)
        self.assertEqual(py_fp.read_text(encoding="utf-8"), "a = 10\nb = 2\nc = 3\nd = 40\ne = 50\n")

        # Verify MCP route defaults to compact receipts and honors verbose=True
        with mock.patch("ctx.self_dev.patch_local_file", return_value={"ok": True}) as m_patch:
            mcp_server._call_tool("local_dev", {"mode": "patch_file", "path": str(py_fp), "old_text": "a", "new_text": "b"})
            self.assertTrue(m_patch.call_args.kwargs["compact"])
            mcp_server._call_tool("local_dev", {"mode": "patch_file", "path": str(py_fp), "old_text": "a", "new_text": "b", "verbose": True})
            self.assertFalse(m_patch.call_args.kwargs["compact"])

    def test_read_console_logs_collapses_polling_noise_and_filters_errors(self) -> None:
        data_dir = self.root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        log_fp = data_dir / "server_console.log"
        entries = [
            '[server] INFO:     127.0.0.1:1 - "GET /api/open-tabs HTTP/1.1" 200 OK',
            '[server] INFO:     127.0.0.1:2 - "GET /api/open-tabs/windows HTTP/1.1" 200 OK',
            '[server] INFO:     127.0.0.1:3 - "GET /api/status HTTP/1.1" 200 OK',
            '[server] ERROR: boom database disk image is malformed',
            '[server] INFO:     127.0.0.1:4 - "GET /api/open-tabs HTTP/1.1" 200 OK',
        ]
        log_fp.write_text("\n".join(entries) + "\n", encoding="utf-8")

        res = self_dev.read_console_logs(root_dir=self.root)
        self.assertEqual(res["omitted_poll_lines"], 4)
        self.assertIn("polling line(s) omitted", res["text"])
        self.assertIn("boom database disk image", res["text"])
        self.assertNotIn("GET /api/open-tabs", res["text"])

        res_err = self_dev.read_console_logs(root_dir=self.root, errors_only=True)
        self.assertEqual(res_err["line_count"], 1)
        self.assertIn("boom database disk image", res_err["text"])

        res_raw = self_dev.read_console_logs(root_dir=self.root, raw=True)
        self.assertEqual(res_raw["line_count"], 5)
        self.assertNotIn("omitted_poll_lines", res_raw)

    def test_scoped_tools_no_longer_duplicate_file_modes_on_canvases_and_options_merge(self) -> None:
        files_tools = {t["name"]: t for t in mcp_server.get_scoped_tools("files")}
        cv_modes = files_tools["canvases"]["inputSchema"]["properties"]["mode"]["enum"]
        self.assertNotIn("read_file", cv_modes)
        self.assertNotIn("patch_file", cv_modes)
        self.assertIn("read_file", files_tools["local_dev"]["inputSchema"]["properties"]["mode"]["enum"])

        # Legacy alias permission still works on /mcp/files
        ok, _ = mcp_server._check_tier_permission("files", "canvases", {"mode": "read_file"})
        self.assertTrue(ok)

        # options bag merges beneath explicit top-level args
        with mock.patch("ctx.self_dev.read_console_logs", return_value={"ok": True}) as m_logs:
            mcp_server._call_tool("local_dev", {"mode": "read_logs", "lines": 12, "options": {"lines": 99, "errors_only": True}})
            self.assertEqual(m_logs.call_args.kwargs["lines"], 12)
            self.assertTrue(m_logs.call_args.kwargs["errors_only"])

    def test_server_skips_duplicate_token_estimate_when_content_has_meta(self) -> None:
        resp = mcp_server.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "help", "arguments": {"topic": "overview"}}}
        )
        server._mcp_record_and_attach_tokens({"method": "tools/call"}, resp, method="tools/call", meta="", dt_ms=1.0)
        self.assertNotIn("_meta", resp["result"])

        no_meta_resp = {"jsonrpc": "2.0", "id": 2, "result": {"tools": []}}
        server._mcp_record_and_attach_tokens({"method": "tools/list"}, no_meta_resp, method="tools/list", meta="", dt_ms=1.0)
        self.assertIn("tok", no_meta_resp["result"]["_meta"])

    def test_shared_gdrive_stub_helper_and_radar_compaction(self) -> None:
        self.assertTrue(db.is_gdrive_stub("gdrive_link", "anything", "cv-1"))
        self.assertTrue(db.is_gdrive_stub("markdown", "Google Workspace Artifact (document)\nDrive ID: abc", "gdrive-abc"))
        self.assertFalse(db.is_gdrive_stub("markdown", "Real hydrated document body " * 30, "gdrive-abc"))

        con = db.connect()
        try:
            now = "2099-01-01T12:00:00.123456Z"
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("gemini-rad1", "gemini", "Radar Chat", now, now, 3, "https://gemini.google.com/app/rad1"),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                ("gemini-rad1", 0, "user", now, "TODO: finish the fractal benchmark next?"),
            )
            # Markdown-typed unhydrated gdrive stub must be excluded by default (#524)
            con.execute(
                "INSERT INTO canvases (id, chat_id, title, type, content, updated) VALUES (?, ?, ?, ?, ?, ?)",
                ("gdrive-stub1", "gemini-rad1", "Stub Doc", "markdown", "Google Workspace Artifact (document)\nDrive ID: 123", now),
            )
            con.execute(
                "INSERT INTO canvases (id, chat_id, title, type, content, updated) VALUES (?, ?, ?, ?, ?, ?)",
                ("cv-real1", "gemini-rad1", "Real Spec", "markdown", "Real specification content for testing radar.", now),
            )
            con.commit()
        finally:
            con.close()

        rad = mcp_server._call_tool("idea_and_lineage", {"mode": "radar", "hours": 720})
        oc_ids = [c["canvas_id"] for c in rad["orphan_canvases"]]
        self.assertIn("cv-real1", oc_ids)
        self.assertNotIn("gdrive-stub1", oc_ids)
        self.assertNotIn("url", rad["open_loops"][0])
        self.assertNotIn("source", rad["open_loops"][0])

    def test_repair_chunks_fts_and_search_engine_recovery(self) -> None:
        from ctx.search_engine import ProductionSearchEngine
        con = db.connect()
        try:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("gemini-fts1", "gemini", "FTS Recovery Chat", "2026-12-26T00:00:00Z", "2026-12-26T00:00:00Z", 1, ""),
            )
            con.execute(
                "INSERT INTO chunks (id, chat_id, idx, text) VALUES (?, ?, ?, ?)",
                (1, "gemini-fts1", 0, "unique fractal recovery needle phrase"),
            )
            con.commit()
            db.repair_chunks_fts(con)
            res = ProductionSearchEngine().search(con, "fractal recovery needle", mode="lexical", limit=5)
            self.assertEqual(len(res.get("results", [])), 1)
            self.assertEqual(res["results"][0]["chat_id"], "gemini-fts1")
        finally:
            con.close()

    def test_connect_scribe_caches_init_and_serializes_ingest(self) -> None:
        import os
        import threading
        scribe_db = self.root / "scribe_test.sqlite"
        orig_scribe = os.environ.get("CHAT_CONTEXT_SCRIBE_DB")
        os.environ["CHAT_CONTEXT_SCRIBE_DB"] = str(scribe_db)
        try:
            with mock.patch("ctx.db.init_db", wraps=db.init_db) as m_init:
                c1 = db.connect_scribe(init=True)
                c1.close()
                c2 = db.connect_scribe(init=True)
                c2.close()
                self.assertEqual(m_init.call_count, 1)

            errors: list[Exception] = []

            def _worker(i: int) -> None:
                wc = db.connect_scribe(init=True)
                try:
                    server._ensure_scribe_table(wc)
                    server.api_scribe_ingest(
                        {"id": f"e-{i}", "text": f"concurrent scribe entry {i}", "url": f"https://example.com/{i}", "site": "web"},
                        con=wc,
                    )
                except Exception as exc:
                    errors.append(exc)
                finally:
                    wc.close()

            threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
        finally:
            if orig_scribe is None:
                os.environ.pop("CHAT_CONTEXT_SCRIBE_DB", None)
            else:
                os.environ["CHAT_CONTEXT_SCRIBE_DB"] = orig_scribe

    def test_is_chat_censored_returns_false_when_table_missing(self) -> None:
        import sqlite3
        from ctx.ingest import is_chat_censored
        mem = sqlite3.connect(":memory:")
        try:
            self.assertFalse(is_chat_censored(mem, chat_id="gemini-missing", url="https://gemini.google.com/app/missing"))
        finally:
            mem.close()


if __name__ == "__main__":
    unittest.main()

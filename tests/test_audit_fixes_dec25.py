"""Targeted tests for the 10-way Chat Context audit bug fixes (2026-12-25)."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ctx import config, db, help_guide, mcp_server, server


class TestAuditFixesDec25(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.orig_db_path = db.DB_PATH
        self.orig_cfg_path = config.CONFIG_PATH
        db.DB_PATH = self.root / "audit_test.sqlite"
        config.CONFIG_PATH = self.root / "config.json"
        db.init_db(db.DB_PATH)

    def tearDown(self) -> None:
        db.DB_PATH = self.orig_db_path
        config.CONFIG_PATH = self.orig_cfg_path
        self._tmp.cleanup()

    def test_grep_files_zoom_no_unbound_grep_used(self) -> None:
        sample = self.root / "sample.py"
        sample.write_text("alpha = 1\nbeta = 'needle_token_xyz'\ngamma = 3\n", encoding="utf-8")
        with mock.patch("ctx.config.get_allowed_folders", return_value=[self.root]):
            res = mcp_server._call_tool(
                "local_dev",
                {"mode": "grep_files", "path": str(self.root), "query": "needle_token_xyz", "zoom": "sentence"},
            )
        self.assertNotIn("error", res)
        self.assertEqual(res["count"], 1)
        self.assertIn(str(sample), res["grouped"])
        self.assertIn("needle_token_xyz", res["grouped"][str(sample)][0]["snippet"])
        self.assertIn(str(sample), res.get("file_sha256", {}))

    def test_list_files_default_limit_matches_schema_25(self) -> None:
        sub = self.root / "files"
        sub.mkdir()
        for i in range(30):
            (sub / f"file_{i:02d}.txt").write_text("x", encoding="utf-8")
        with mock.patch("ctx.config.get_allowed_folders", return_value=[sub]):
            res = mcp_server._call_tool(
                "local_dev",
                {"mode": "list_files", "path": str(sub), "files_only": True},
            )
        self.assertEqual(res["total_files"], 30)
        self.assertEqual(res["count"], 25)
        self.assertTrue(res["has_more"])

    def test_help_overview_includes_chat_ids_in_pack_example(self) -> None:
        ov = help_guide.get_help("overview")
        self.assertTrue(ov["ok"])
        self.assertIn("get_context_pack(chat_ids=[...], query=...)", ov["markdown"])

    def test_audit_cleanup_honors_explicit_include_ids_with_compact(self) -> None:
        con = db.connect()
        try:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("chat-1", "gemini", "Audit Chat", "2026-12-25T00:00:00Z", "2026-12-25T00:00:00Z", 0, "https://example.com/a"),
            )
            for i in range(2):
                con.execute(
                    "INSERT INTO canvases (id, chat_id, title, type, content, updated) VALUES (?, ?, ?, ?, ?, ?)",
                    (f"dup-{i}", "chat-1", "Same Title", "markdown", "same body", f"2026-12-25T00:0{i}:00Z"),
                )
            con.commit()
        finally:
            con.close()

        res_def = mcp_server._call_tool("canvases", {"mode": "audit_cleanup", "compact": True})
        self.assertIn("sample_ids", res_def["duplicate_title_groups"][0])
        self.assertNotIn("ids", res_def["duplicate_title_groups"][0])

        res_inc = mcp_server._call_tool("canvases", {"mode": "audit_cleanup", "compact": True, "include_ids": True})
        self.assertIn("ids", res_inc["duplicate_title_groups"][0])

    def test_get_related_strips_empty_and_null_keys(self) -> None:
        fake_rel = [
            {
                "chat_id": "c-2",
                "title": "Related",
                "score": 0.9,
                "summary": "",
                "tags": [],
                "project_name": None,
                "meta": {},
            }
        ]
        with mock.patch("ctx.server.related", return_value=fake_rel):
            res = mcp_server._call_tool("search_chats", {"mode": "related", "chat_id": "c-1"})
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0], {"chat_id": "c-2", "title": "Related", "score": 0.9})

    def test_memory_notes_list_filters_done_when_include_done_false(self) -> None:
        r1 = mcp_server._call_tool(
            "memory_notes",
            {"mode": "save", "title": "Open Task", "content": "This task is still open and actively tracked for the project.", "project_name": "Proj", "task_status": "todo", "_approved": True},
        )
        r2 = mcp_server._call_tool(
            "memory_notes",
            {"mode": "save", "title": "Done Task", "content": "This task has been finished and verified in the previous sprint.", "project_name": "Proj", "task_status": "done", "_approved": True},
        )
        self.assertTrue(r1.get("ok"), r1)
        self.assertTrue(r2.get("ok"), r2)
        self.assertFalse(r1.get("skipped"), r1)
        self.assertFalse(r2.get("skipped"), r2)
        lst_default = mcp_server._call_tool("memory_notes", {"mode": "list", "limit": 10})
        t_idx = lst_default["f"].index("title")
        titles_default = [row[t_idx] for row in lst_default["n"]]
        self.assertIn("Open Task", titles_default, f"r1={r1} r2={r2} lst={lst_default}")
        self.assertNotIn("Done Task", titles_default)

        lst_all = mcp_server._call_tool("memory_notes", {"mode": "list", "limit": 10, "include_done": True})
        titles_all = [row[t_idx] for row in lst_all["n"]]
        self.assertIn("Open Task", titles_all)
        self.assertIn("Done Task", titles_all)

    def test_get_chat_match_messages_only_honors_negative_offset(self) -> None:
        con = db.connect()
        try:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("c-mmo", "gemini", "MMO Test", "2026-12-25T00:00:00Z", "2026-12-25T01:00:00Z", 3, "https://example.com/mmo"),
            )
            for i, txt in enumerate(["alpha hit one", "alpha hit two", "alpha hit three"]):
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                    ("c-mmo", i, "user", f"2026-12-25T00:0{i}:00Z", txt),
                )
            con.commit()
        finally:
            con.close()

        res = mcp_server._call_tool(
            "get_chat",
            {"mode": "single", "chat_id": "c-mmo", "query": "alpha", "match_messages_only": True, "offset": -1},
        )
        self.assertEqual(res["chats"][0]["returned"], 1)
        self.assertIn("alpha hit three", res["chats"][0]["messages"][0]["text"])

    def test_get_context_pack_no_match_does_not_dump_full_transcript(self) -> None:
        con = db.connect()
        try:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("c-pack", "gemini", "Pack Chat", "2026-12-25T00:00:00Z", "2026-12-25T01:00:00Z", 1, "https://example.com/p"),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                ("c-pack", 0, "assistant", "2026-12-25T00:01:00Z", "UNRELATED_BULK_TEXT " * 200),
            )
            con.commit()
            resp = server.pack({"chat_ids": ["c-pack"], "query": "zzzznonexistenttoken999", "max_chars": 12000}, con=con)
            body = resp.body.decode("utf-8", errors="replace")
        finally:
            con.close()
        self.assertIn("no excerpts matched query", body)
        self.assertNotIn("UNRELATED_BULK_TEXT", body)


if __name__ == "__main__":
    unittest.main()

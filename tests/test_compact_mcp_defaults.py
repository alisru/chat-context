import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ctx import config, db, mcp_server, task_board


class TestCompactMcpDefaults(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.orig_db_path = db.DB_PATH
        self.orig_cfg_path = config.CONFIG_PATH
        db.DB_PATH = self.root / "test_compact.sqlite"
        config.CONFIG_PATH = self.root / "config.json"
        db.init_db(db.DB_PATH)

    def tearDown(self):
        db.DB_PATH = self.orig_db_path
        config.CONFIG_PATH = self.orig_cfg_path
        self._tmp.cleanup()

    def test_slugify_board_segment_avoids_collision_and_clipping(self):
        self.assertEqual(task_board.slugify_board_segment("Chat Context"), "chat-context")
        self.assertEqual(
            task_board.slugify_board_segment("Chat Context Critiques"),
            "chat-context-critiques",
        )
        self.assertNotEqual(
            task_board.slugify_board_segment("Chat Context"),
            task_board.slugify_board_segment("Chat Context Critiques"),
        )
        self.assertEqual(
            task_board.slugify_board_segment("Body of Man Welfare Survey"),
            "body-of-man-welfare-survey",
        )
        self.assertEqual(
            task_board.slugify_board_segment("Local-First Semantic Retrieval Architecture"),
            "local-first-semantic-retrieval-architecture",
        )

    def test_search_chats_compact_defaults_and_opt_in_flags(self):
        fake_res = {
            "results": [
                {
                    "chat_id": "gemini-abc",
                    "title": "Peek Explorer",
                    "snippet": "matching snippet",
                    "summary": "",
                    "tags": [],
                    "project_name": None,
                    "summarized_at": "",
                    "served_files": [{"name": "a.py"}],
                    "served_files_total": 1,
                    "canvas_titles": ["Spec"],
                    "canvas_titles_total": 1,
                }
            ],
            "total": 1,
            "total_count": 1,
            "offset": 0,
            "degraded": None,
            "diagnostics": {},
            "canvases": [{"id": "c1", "title": "Spec"}],
        }
        with mock.patch("ctx.server.search", return_value=fake_res):
            r_def = mcp_server._call_tool("search_chats", {"query": "Peek Explorer", "k": 5})
            self.assertNotIn("total", r_def)
            self.assertEqual(r_def["total_count"], 1)
            self.assertNotIn("canvases", r_def)
            self.assertNotIn("degraded", r_def)
            self.assertNotIn("diagnostics", r_def)
            self.assertNotIn("offset", r_def)
            item = r_def["results"][0]
            for gone in ("summary", "tags", "project_name", "summarized_at", "served_files", "served_files_total", "canvas_titles", "canvas_titles_total"):
                self.assertNotIn(gone, item)

            r_opt = mcp_server._call_tool(
                "search_chats",
                {"query": "Peek Explorer", "k": 5, "include_artifacts": True, "include_canvases": True},
            )
            self.assertIn("canvases", r_opt)
            self.assertEqual(r_opt["results"][0]["served_files"], [{"name": "a.py"}])
            self.assertEqual(r_opt["results"][0]["canvas_titles"], ["Spec"])

    def test_memory_notes_list_truncates_strips_empty_and_no_dup_est_tokens(self):
        long_body = "x" * 350
        saved = mcp_server._call_tool(
            "memory_notes",
            {"mode": "save", "title": "Long note", "content": long_body, "project_name": "Chat Context"},
        )
        self.assertTrue(saved["ok"])

        # compact=True is now the default for memory_notes(mode='list')
        lst_comp = mcp_server._call_tool("memory_notes", {"mode": "list", "limit": 5})
        self.assertIsInstance(lst_comp, dict)
        self.assertIn("f", lst_comp)
        self.assertIn("n", lst_comp)
        self.assertEqual(len(lst_comp["n"]), 1)

        lst = mcp_server._call_tool("memory_notes", {"mode": "list", "limit": 5, "compact": False})
        self.assertEqual(len(lst), 1)
        note = lst[0]
        self.assertTrue(note.get("truncated"))
        self.assertLessEqual(len(note["content"]), 183)
        self.assertTrue(note["content"].endswith("..."))
        for k, v in note.items():
            self.assertIsNotNone(v)
            self.assertNotEqual(v, "")
            self.assertNotEqual(v, [])
            self.assertNotEqual(v, {})
        self.assertNotIn("is_superseded", note)

        # _format_tool_result drops duplicate top-level est_tokens on list outputs
        wrapped = mcp_server._format_tool_result(lst)
        meta_obj = json.loads(wrapped["content"][1]["text"])
        self.assertIn("_meta", meta_obj)
        self.assertIn("est_tokens", meta_obj["_meta"])
        self.assertNotIn("est_tokens", meta_obj)

        # full=True preserves untruncated body
        lst_full = mcp_server._call_tool("memory_notes", {"mode": "list", "limit": 5, "full": True})
        self.assertEqual(lst_full[0]["content"], long_body)
        self.assertNotIn("truncated", lst_full[0])

    def test_get_chat_recent_turns_max_chars_per_msg(self):
        con = db.connect()
        try:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("gemini-test1", "gemini", "Long Turn Chat", "2026-12-25T00:00:00Z", "2026-12-25T01:00:00Z", 1, "https://example.com/1"),
            )
            big = "A" * 2500
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                ("gemini-test1", 0, "assistant", "2026-12-25T00:01:00Z", big),
            )
            con.commit()
        finally:
            con.close()

        r_def = mcp_server._call_tool("get_chat", {"mode": "recent_turns", "chat_id": "gemini-test1", "turns_per_chat": 6})
        m = r_def[0]["recent_turns"][0]
        self.assertTrue(m["truncated"])
        self.assertEqual(m["full_chars"], 2500)
        self.assertEqual(len(m["text"]), 803)

        r_unl = mcp_server._call_tool("get_chat", {"mode": "recent_turns", "chat_id": "gemini-test1", "max_chars_per_msg": 0})
        m_unl = r_unl[0]["recent_turns"][0]
        self.assertNotIn("truncated", m_unl)
        self.assertEqual(len(m_unl["text"]), 2500)

    def test_continue_chat_digest_dedupes_caps_and_omits_raw_ids(self):
        con = db.connect()
        try:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("gemini-dig1", "gemini", "Digest Chat", "2026-12-25T00:00:00Z", "2026-12-25T01:00:00Z", 1, "https://example.com/d"),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                ("gemini-dig1", 0, "user", "2026-12-25T00:01:00Z", "hello"),
            )
            titles = ["Dup Title", "dup title", "Two", "Three", "Four", "Five", "Six"]
            for i, title in enumerate(titles):
                con.execute(
                    "INSERT INTO canvases (id, chat_id, title, type, content, updated) VALUES (?, ?, ?, ?, ?, ?)",
                    (f"cv-{i}", "gemini-dig1", title, "markdown", "body", f"2026-12-25T00:0{i}:00Z"),
                )
            con.commit()
        finally:
            con.close()

        d_def = mcp_server._call_tool("continue_chat", {"mode": "digest", "chat_id": "gemini-dig1"})
        self.assertEqual(len(d_def["canvases"]), 5)
        self.assertEqual(d_def["canvases_total"], 6)
        self.assertNotIn("id", d_def["canvases"][0])
        self.assertNotIn("updated", d_def["canvases"][0])

        d_ids = mcp_server._call_tool("continue_chat", {"mode": "digest", "chat_id": "gemini-dig1", "include_ids": True})
        self.assertEqual(len(d_ids["canvases"]), 5)
        self.assertIn("id", d_ids["canvases"][0])
        self.assertIn("updated", d_ids["canvases"][0])


if __name__ == "__main__":
    unittest.main()

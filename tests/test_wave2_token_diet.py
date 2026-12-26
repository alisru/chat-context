"""Targeted tests for Wave 2 Chat Context Token-Diet & P0 Security fixes."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ctx import config, db, mcp_server


class _FakeHTTPResp:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestWave2TokenDiet(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.orig_db_path = db.DB_PATH
        self.orig_cfg_path = config.CONFIG_PATH
        db.DB_PATH = self.root / "wave2_test.sqlite"
        config.CONFIG_PATH = self.root / "config.json"
        db.init_db(db.DB_PATH)

    def tearDown(self) -> None:
        db.DB_PATH = self.orig_db_path
        config.CONFIG_PATH = self.orig_cfg_path
        self._tmp.cleanup()

    def test_p0_499_export_prompts_doc_tier_and_out_path_strip(self) -> None:
        self.assertNotIn("export_prompts_doc", mcp_server._TIER_CHAT_TOOLS)
        self.assertIn("export_prompts_doc", mcp_server._TIER_FILE_DIRECT_TOOLS)

        for tier in ("chats", "canvases"):
            res = mcp_server.handle_scoped_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "export_prompts_doc", "arguments": {"query": "test"}},
                },
                tier=tier,
            )
            self.assertIn("error", res)
            self.assertEqual(res["error"]["code"], -32003)

            res_mode = mcp_server.handle_scoped_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "get_chat", "arguments": {"mode": "export_prompts", "query": "test"}},
                },
                tier=tier,
            )
            self.assertIn("error", res_mode)
            self.assertEqual(res_mode["error"]["code"], -32003)

            with mock.patch("ctx.mcp_server._call_tool", return_value={"ok": True}) as m_call:
                mcp_server.handle_scoped_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "list_recent",
                            "arguments": {
                                "out_path": "evil.md",
                                "output_path": "evil2.md",
                                "save_path": "evil3.md",
                                "limit": 5,
                            },
                        },
                    },
                    tier=tier,
                )
                called_args = m_call.call_args[0][1]
                for k in ("out_path", "output_path", "save_path"):
                    self.assertNotIn(k, called_args)

        allowed, _ = mcp_server._check_tier_permission("files", "export_prompts_doc", {})
        self.assertTrue(allowed)

    def test_p1_502_secret_masking_on_canvases_and_notes(self) -> None:
        fake_secret = "sk-proj-1234567890abcdefghijklmnop"
        for tool_name in ("get_canvas", "list_canvases", "get_canvas_node", "diff_canvas", "memory_notes"):
            self.assertIn(tool_name, mcp_server._SECRET_MASKED_TOOLS)
            with mock.patch("ctx.mcp_server._call_tool_raw", return_value={"body": f"key={fake_secret}"}):
                out = mcp_server._call_tool(tool_name, {"mode": "list"})
                self.assertNotIn(fake_secret, json.dumps(out))

        with mock.patch("ctx.mcp_server._call_tool_raw", return_value={"content": f"token={fake_secret}"}):
            for mode in ("get", "list", "get_node", "diff", ""):
                out = mcp_server._call_tool("canvases", {"mode": mode})
                self.assertNotIn(fake_secret, json.dumps(out))

    def test_p1_503_list_open_tabs_compact_defaults(self) -> None:
        payload = {
            "ok": True,
            "tabs": [
                {
                    "tab_id": 1,
                    "title": "Gemini Thread",
                    "url": "https://gemini.google.com/app/abc?utm_source=x&google_abuse=1&sxsrf=2&fbs=3&mstk=4&gs_lp=5&ved=6&keep=yes",
                    "chat_id": "gemini-abc",
                    "source": "gemini",
                    "group_id": -1,
                    "group_title": "",
                    "group_color": "grey",
                    "active": False,
                    "pinned": False,
                    "empty_str": "",
                },
                {
                    "tab_id": 2,
                    "title": "Random News",
                    "url": "https://news.example.com/article",
                    "group_id": -1,
                },
            ],
        }
        with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResp(payload)):
            res = mcp_server._call_tool("list_open_tabs", {})
        self.assertEqual(res["total_tabs"], 2)
        self.assertEqual(res["non_ai_omitted"], 1)
        self.assertEqual(res["count"], 1)
        tab = res["tabs"][0]
        self.assertEqual(tab["url"], "https://gemini.google.com/app/abc?keep=yes")
        self.assertNotIn("source", tab)
        self.assertNotIn("group_id", tab)
        self.assertNotIn("group_title", tab)
        self.assertNotIn("group_color", tab)
        self.assertNotIn("active", tab)
        self.assertNotIn("pinned", tab)
        self.assertNotIn("empty_str", tab)

        with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResp(payload)):
            full = mcp_server._call_tool("list_open_tabs", {"ai_only": False, "compact": False})
        self.assertEqual(full["count"], 2)
        self.assertNotIn("non_ai_omitted", full)

    def test_p1_504_memory_notes_board_and_ready_default_compact(self) -> None:
        mcp_server._call_tool(
            "memory_notes",
            {"mode": "save", "title": "Board Task", "content": "Details for board task", "project_name": "Proj", "task_status": "todo", "_approved": True},
        )
        with mock.patch("ctx.task_board.get_trello_board", return_value={"ok": True}) as m_board:
            mcp_server._call_tool("memory_notes", {"mode": "board", "project_name": "Proj"})
            self.assertTrue(m_board.call_args.kwargs["compact"])
            mcp_server._call_tool("memory_notes", {"mode": "ready", "project_name": "Proj"})
            self.assertTrue(m_board.call_args.kwargs["compact"])
            mcp_server._call_tool("memory_notes", {"mode": "board", "project_name": "Proj", "compact": False})
            self.assertFalse(m_board.call_args.kwargs["compact"])

    def test_p1_506_list_files_defaults_compact_and_files_only(self) -> None:
        sub = self.root / "repo"
        sub.mkdir()
        (sub / "subdir").mkdir()
        (sub / "a.py").write_text("x=1\n", encoding="utf-8")
        with mock.patch("ctx.config.get_allowed_folders", return_value=[sub]):
            res_def = mcp_server._call_tool("local_dev", {"mode": "list_files", "path": str(sub)})
            self.assertNotIn("dirs", res_def)
            self.assertEqual(res_def["count"], 1)
            self.assertNotIn("root", res_def["files"][0])

            res_dirs_compact = mcp_server._call_tool("local_dev", {"mode": "list_files", "path": str(sub), "files_only": False})
            self.assertEqual(res_dirs_compact["dirs"], ["subdir"])

            res_dirs_full = mcp_server._call_tool(
                "local_dev", {"mode": "list_files", "path": str(sub), "files_only": False, "compact": False}
            )
            self.assertIsInstance(res_dirs_full["dirs"][0], dict)

    def test_p1_505_continue_chat_strips_verbose_sidecars_by_default(self) -> None:
        fake_res = {
            "found": True,
            "chat": {
                "id": "gemini-1",
                "title": "Test Chat",
                "source": "gemini",
                "n_msgs": 12,
                "updated": "2026-12-25T10:00:00Z",
                "url": "https://gemini.google.com/app/1",
                "workspace": "default",
                "extra_verbose": "noise",
            },
            "continuation_brief": "brief text",
            "semantic_state": {"ok": True},
            "v57_stats": {"turns": 12},
            "estimated_tokens": 250,
            "original_goal": "dup goal",
            "locked_decisions": ["dec 1"],
            "open_loops": ["loop 1"],
            "linked_canvases": [{"id": "c1"}],
            "cross_session_reflection": {"x": 1},
            "sampling": {"mode": "full"},
            "alternate_matches": [{"id": "alt"}],
            "active_tab": {"tab_id": 99},
        }
        with mock.patch("ctx.chat_continuation.ChatContinuationEngine.continue_chat", return_value=fake_res):
            slim = mcp_server._call_tool("continue_chat", {"chat_name": "Test Chat"})
            self.assertIn("continuation_brief", slim)
            self.assertIn("semantic_state", slim)
            self.assertIn("v57_stats", slim)
            self.assertEqual(slim["chat"], {"id": "gemini-1", "title": "Test Chat", "source": "gemini", "n_msgs": 12, "updated": "2026-12-25T10:00:00Z"})
            for k in ("original_goal", "locked_decisions", "open_loops", "linked_canvases", "cross_session_reflection", "sampling", "alternate_matches", "active_tab"):
                self.assertNotIn(k, slim)

            raw = mcp_server._call_tool("continue_chat", {"chat_name": "Test Chat", "include_raw": True})
            self.assertIn("original_goal", raw)
            self.assertIn("locked_decisions", raw)

    def test_p2_511_audit_cleanup_gdrive_stub_and_prefix_naming(self) -> None:
        con = db.connect()
        try:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("chat-a", "gemini", "A", "2026-12-25T00:00:00Z", "2026-12-25T00:00:00Z", 0, "https://example.com/a"),
            )
            con.execute(
                "INSERT INTO canvases (id, chat_id, title, type, content, updated) VALUES (?, ?, ?, ?, ?, ?)",
                ("gd-1", "chat-a", "Drive Doc", "gdrive_link", "Google Workspace Artifact (stub)", "2026-12-25T00:00:00Z"),
            )
            for i in range(2):
                con.execute(
                    "INSERT INTO canvases (id, chat_id, title, type, content, updated) VALUES (?, ?, ?, ?, ?, ?)",
                    (f"p-{i}", "chat-a", f"P{i}", "markdown", "same prefix body", f"2026-12-25T00:0{i}:00Z"),
                )
            con.commit()
        finally:
            con.close()

        res = mcp_server._call_tool("canvases", {"mode": "audit_cleanup"})
        self.assertEqual(res["gdrive_link_stub_total"], 1)
        self.assertIn("duplicate_content_prefix_groups", res)
        self.assertEqual(res["duplicate_content_match_method"], "substr_2000_prefix")
        self.assertNotIn("duplicate_content_hash_groups", res)

    def test_list_recent_compaction(self) -> None:
        con = db.connect()
        try:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url, workspace) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("c-lr1", "gemini", "Same Title", "2026-12-25T10:20:30.123456Z", "2026-12-25T11:22:33.999Z", 1, None, "default"),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                ("c-lr1", 0, "user", "2026-12-25T11:22:33.999Z", "Same Title"),
            )
            con.commit()
        finally:
            con.close()

        rows = mcp_server._call_tool("list_recent", {"limit": 5})
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertNotIn("url", r)
        self.assertNotIn("workspace", r)
        self.assertNotIn("last_turn_preview", r)
        self.assertEqual(r["started"], "2026-12-25T10:20:30Z")
        self.assertEqual(r["updated"], "2026-12-25T11:22:33Z")


if __name__ == "__main__":
    unittest.main()

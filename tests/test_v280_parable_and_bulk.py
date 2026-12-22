import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ctx import chat_continuation_paragon, mcp_server, parable_engine


class TestV280ParableAndBulk(unittest.TestCase):
    def test_parable_engine_blocker_fixes(self):
        self.assertEqual(
            parable_engine.analyze_clause("We are building a residential shed construction calculator.")["vertex"],
            "will_be",
        )
        self.assertEqual(
            parable_engine.analyze_clause("The 3D Yes/No field models opposition.")["vertex"],
            "is",
        )
        self.assertEqual(
            parable_engine.analyze_clause("merge conflict dialog test frames")["vertex"],
            "is",
        )
        self.assertEqual(
            parable_engine.analyze_clause("We will use Traefik for TLS termination.")["vertex"],
            "will_be",
        )
        self.assertEqual(
            parable_engine.analyze_clause("Had we rewritten the backend in Haskell, hiring would have stalled.")["vertex"],
            "may_be",
        )

    def test_paragon_reexports(self):
        self.assertIs(chat_continuation_paragon.analyze_clause, parable_engine.analyze_clause)
        self.assertIs(chat_continuation_paragon.run_parable_session, parable_engine.run_parable_session)

    def test_bulk_get_and_export_prompts_doc(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "test_chats.sqlite"
            con = sqlite3.connect(str(db_path))
            con.row_factory = sqlite3.Row
            con.executescript(
                """
                CREATE TABLE chats (
                    id TEXT PRIMARY KEY, source TEXT, title TEXT, started TEXT, updated TEXT, n_msgs INTEGER, url TEXT
                );
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, idx INTEGER, role TEXT, ts TEXT, text TEXT
                );
                CREATE VIRTUAL TABLE chunks_fts USING fts5(text, chat_id UNINDEXED);
                """
            )
            con.execute(
                "INSERT INTO chats VALUES ('c1', 'gemini', 'Peek Explorer Start', '2026-01-01T10:00:00Z', '2026-01-01T10:05:00Z', 3, '')"
            )
            con.execute(
                "INSERT INTO chats VALUES ('c2', 'claude', 'Peek Explorer Tabs', '2026-01-02T10:00:00Z', '2026-01-02T10:05:00Z', 2, '')"
            )
            con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c1', 0, 'user', '2026-01-01T10:00:00Z', 'Build Peek Explorer tree view.')")
            con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c1', 1, 'assistant', '2026-01-01T10:01:00Z', 'Here is a long assistant answer.')")
            con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c1', 2, 'user', '2026-01-01T10:02:00Z', 'Build Peek Explorer tree view.')")
            con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c2', 0, 'user', '2026-01-02T10:00:00Z', 'Add dual-pane tabs to Peek Explorer.')")
            con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c2', 1, 'assistant', '2026-01-02T10:01:00Z', 'Sure, adding tabs.')")
            con.execute("INSERT INTO chunks_fts (text, chat_id) VALUES ('Peek Explorer tree view', 'c1')")
            con.execute("INSERT INTO chunks_fts (text, chat_id) VALUES ('Peek Explorer dual-pane tabs', 'c2')")
            con.commit()

            out_md = tmp_path / "peek_prompts.md"
            con.close()
            def _open_con(*_a, **_kw):
                c = sqlite3.connect(str(db_path))
                c.row_factory = sqlite3.Row
                return c
            with mock.patch.object(mcp_server, "connect", side_effect=_open_con):
                # 1. get_chat bulk mode
                bulk_res = mcp_server._call_tool("get_chat", {"chat_ids": ["c1", "c2"], "roles": ["user"]})
                self.assertEqual(bulk_res["mode"], "inline")
                self.assertEqual(bulk_res["chats_matched"], 2)
                self.assertEqual(bulk_res["messages_returned"], 2)  # deduped user prompts only

                # 2. export_prompts_doc direct-to-file
                exp_res = mcp_server._call_tool(
                    "export_prompts_doc",
                    {"query": "Peek Explorer", "out_path": str(out_md), "include_parable": True},
                )
                self.assertEqual(exp_res["mode"], "file_export")
                self.assertEqual(exp_res["chats_matched"], 2)
                self.assertEqual(exp_res["messages_returned"], 2)
                self.assertTrue(out_md.exists())
                md_text = out_md.read_text(encoding="utf-8")
                self.assertIn("Build Peek Explorer tree view.", md_text)
                self.assertIn("Add dual-pane tabs to Peek Explorer.", md_text)
                self.assertNotIn("Here is a long assistant answer.", md_text)



    def test_sql_role_filter_before_limit_and_exclude_subagents(self):
        core_list = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]["tools"]
        full_list = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, full=True)["result"]["tools"]
        self.assertEqual(len(core_list), len(mcp_server.CORE_TOOLS))
        self.assertEqual(len(full_list), len(mcp_server.TOOLS))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "test_sql_role.sqlite"
            con = sqlite3.connect(str(db_path))
            con.row_factory = sqlite3.Row
            con.executescript(
                """
                CREATE TABLE chats (id TEXT PRIMARY KEY, source TEXT, title TEXT, started TEXT, updated TEXT, n_msgs INTEGER, url TEXT);
                CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, idx INTEGER, role TEXT, ts TEXT, text TEXT);
                CREATE VIRTUAL TABLE chunks_fts USING fts5(text, chat_id UNINDEXED);
                """
            )
            con.execute("INSERT INTO chats VALUES ('long1', 'gemini', 'Peek Explorer Long', '2026-01-01T10:00:00Z', '2026-01-01T10:05:00Z', 251, '')")
            for i in range(250):
                con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('long1', ?, 'assistant', '2026-01-01T10:01:00Z', ?)", (i, f"Assistant noise {i}"))
            con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('long1', 250, 'user', '2026-01-01T10:02:00Z', 'Final user prompt after 250 assistant msgs.')")

            con.execute("INSERT INTO chats VALUES ('sub1', 'gemini', 'Parable Cell Cookoff Optimization', '2026-01-02T10:00:00Z', '2026-01-02T10:05:00Z', 1, '')")
            con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('sub1', 0, 'user', '2026-01-02T10:00:00Z', 'Your gender ratio is 50M/50F. Peek Explorer test.')")
            con.execute("INSERT INTO chunks_fts (text, chat_id) VALUES ('Peek Explorer', 'long1')")
            con.execute("INSERT INTO chunks_fts (text, chat_id) VALUES ('Peek Explorer', 'sub1')")
            con.commit()
            con.close()

            def _open_con(*_a, **_kw):
                c = sqlite3.connect(str(db_path))
                c.row_factory = sqlite3.Row
                return c

            out_md = tmp_path / "long_prompts.md"
            with mock.patch.object(mcp_server, "connect", side_effect=_open_con):
                res = mcp_server._call_tool(
                    "get_chat",
                    {"mode": "export_prompts", "query": "Peek Explorer", "max_messages_per_chat": 5, "out_path": str(out_md)},
                )
                self.assertEqual(res["chats_matched"], 1)  # sub1 excluded!
                self.assertEqual(res["messages_returned"], 1)  # user prompt at idx 250 found despite max_messages_per_chat=5!
                self.assertIn("Final user prompt after 250 assistant msgs.", out_md.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

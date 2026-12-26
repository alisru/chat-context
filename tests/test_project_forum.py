import tempfile
import unittest
from pathlib import Path

from ctx import config, db, mcp_server, task_board


class TestProjectForum(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.orig_db_path = db.DB_PATH
        self.orig_cfg_path = config.CONFIG_PATH
        db.DB_PATH = self.root / "test_forum.sqlite"
        config.CONFIG_PATH = self.root / "config.json"
        db.init_db(db.DB_PATH)

    def tearDown(self):
        db.DB_PATH = self.orig_db_path
        config.CONFIG_PATH = self.orig_cfg_path
        self._tmp.cleanup()

    def test_forum_boards_posts_replies_and_slug_resolution(self):
        # Create a top-level non-task forum post
        p1 = mcp_server._call_tool(
            "memory_notes",
            {
                "mode": "post",
                "project_name": "Chat Context/MCP & Self-Dev",
                "title": "Token diet audit",
                "content": "list_files auto-hides dirs on glob; grep_files skips noisy roots.",
                "author": "gemini",
                "tags": ["tokens", "mcp"],
            },
        )
        self.assertTrue(p1["ok"])
        self.assertEqual(p1["sem_id"], f"chat-context/mcp-self-dev:{p1['id']}")

        # Second post using semantic slug resolves back to canonical board name (no dup board!)
        p2 = mcp_server._call_tool(
            "memory_notes",
            {
                "mode": "post",
                "board": "chat-context/mcp-self-dev",
                "title": "Follow-up task",
                "content": "Check CSP allow-same-origin failure in ctx/server.py.",
                "task_status": "todo",
                "priority": "p1",
                "gluon_vertex": "can_be",
                "author": "claude",
            },
        )
        self.assertTrue(p2["ok"])
        self.assertTrue(p2["sem_id"].startswith("chat-context/mcp-self-dev:"))

        # Add two short replies (< 24 chars, same default title "Re: ...") via sem_id and int id
        r1 = mcp_server._call_tool(
            "memory_notes",
            {"mode": "post", "parent_id": p1["sem_id"], "content": "Verified ok.", "author": "claude"},
        )
        r2 = mcp_server._call_tool(
            "memory_notes",
            {"mode": "post", "parent_id": p1["id"], "content": "Merged note.", "author": "codex"},
        )
        self.assertTrue(r1["ok"] and r2["ok"])
        self.assertNotEqual(r1["id"], r2["id"])
        self.assertEqual(r1["parent_id"], p1["id"])
        self.assertEqual(r2["parent_id"], p1["id"])

        # Forum index returns nested arrays with ONE canonical board
        idx = mcp_server._call_tool("memory_notes", {"mode": "forum"})
        self.assertEqual(len(idx["b"]), 1)
        self.assertEqual(idx["b"][0][0], "chat-context")
        self.assertEqual(idx["b"][0][1], "Chat Context")
        self.assertEqual(idx["b"][0][2], 2)  # 2 top-level posts
        self.assertEqual(idx["b"][0][3], 2)  # 2 replies

        # Board posts view includes both plain post and task post (not replies)
        bv = mcp_server._call_tool("memory_notes", {"mode": "forum", "board": "chat-context/mcp-self-dev"})
        self.assertEqual(bv["b"], "chat-context/mcp-self-dev")
        self.assertEqual(bv["n"], 2)
        titles = [row[1] for row in bv["p"]]
        self.assertIn("Token diet audit", titles)
        self.assertIn("Follow-up task", titles)
        # reply count on p1 row == 2
        p1_row = [row for row in bv["p"] if row[1] == "Token diet audit"][0]
        self.assertEqual(p1_row[6], 2)

        # Thread view returns post + both replies in order
        th = mcp_server._call_tool("memory_notes", {"mode": "thread", "sem_id": p1["sem_id"]})
        self.assertEqual(th["t"][0], p1["sem_id"])
        self.assertEqual(len(th["r"]), 2)
        self.assertEqual([x[1] for x in th["r"]], ["claude", "codex"])
        self.assertEqual([x[3] for x in th["r"]], ["Verified ok.", "Merged note."])

    def test_list_filters_by_project_compact_and_board_compat(self):
        mcp_server._call_tool(
            "memory_notes",
            {
                "mode": "post",
                "project_name": "Alpha Proj",
                "title": "Alpha note",
                "content": "Alpha body for project indexing check.",
                "author": "gemini",
            },
        )
        mcp_server._call_tool(
            "memory_notes",
            {
                "mode": "post",
                "project_name": "Beta Proj",
                "title": "Beta task",
                "content": "Beta body for kanban compatibility check.",
                "task_status": "todo",
                "priority": "p0",
                "author": "gemini",
            },
        )

        # list filters by project_name (compact=False returns full list of dicts)
        l_alpha = mcp_server._call_tool("memory_notes", {"mode": "list", "project_name": "Alpha Proj", "compact": False})
        self.assertEqual(len(l_alpha), 1)
        self.assertEqual(l_alpha[0]["title"], "Alpha note")
        self.assertEqual(l_alpha[0]["project_name"], "Alpha Proj")

        l_comp = mcp_server._call_tool("memory_notes", {"mode": "list", "project_name": "alpha-proj", "compact": True})
        self.assertEqual(l_comp["f"][0], "id")
        self.assertEqual(len(l_comp["n"]), 1)
        self.assertEqual(l_comp["n"][0][2], "Alpha note")

        # explicit compact=False board preserves Dashboard UI keys
        b_full = mcp_server._call_tool("memory_notes", {"mode": "board", "project_name": "Beta Proj", "compact": False})
        for k in ("scope", "projects", "ready_count", "ready_tasks", "guardrails", "columns", "markdown"):
            self.assertIn(k, b_full)

        # compact board returns nested arrays
        b_comp = mcp_server._call_tool("memory_notes", {"mode": "board", "project_name": "Beta Proj", "compact": True})
        self.assertIn("tf", b_comp)
        self.assertEqual(len(b_comp["t"]), 1)
        self.assertEqual(b_comp["t"][0][1], "Beta task")

    def test_memory_notes_schema_exposes_forum_modes(self):
        schema = next(t for t in mcp_server.CORE_TOOLS if t["name"] == "memory_notes")
        modes = schema["inputSchema"]["properties"]["mode"]["enum"]
        for m in ("forum", "thread", "post"):
            self.assertIn(m, modes)


if __name__ == "__main__":
    unittest.main()

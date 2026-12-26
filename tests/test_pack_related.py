import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient


class TestRelatedContextPack(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ctx_pack_rel_")
        self.db_path = Path(self._tmp.name) / "pack_rel.sqlite"
        self._orig_db = os.environ.get("CHAT_CONTEXT_DB")
        os.environ["CHAT_CONTEXT_DB"] = str(self.db_path)

        from ctx import db as db_mod
        self._db_mod = db_mod
        self._orig_db_path = db_mod.DB_PATH
        db_mod.DB_PATH = self.db_path
        db_mod.init_db(self.db_path)

        from ctx.arm_organize import ensure_organize_columns
        from ctx import server as srv_mod

        con = db_mod.connect(self.db_path)
        ensure_organize_columns(con)

        # Chat 1: relevant content sits right in the MIDDLE (would be lost by blind head+tail slicing)
        head_pad = "Intro greeting filler. " * 120
        middle_gold = "CRITICAL_MIDDLE_SIGNAL: Functional atheism occurs when labels contradict action output."
        tail_pad = "Closing tangent chatter. " * 120

        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace, summary, project_name) "
            "VALUES (?, 'gemini', ?, '2026-12-20T00:00:00Z', '2026-12-20T01:00:00Z', 3, 'default', ?, ?)",
            (
                "chat-mid-1",
                "Universal Belief Template",
                "Saved summary: maps functional atheism and hypocrisy across traditions.",
                "Epistemic Philosophy",
            ),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, text) VALUES (?, 0, 'user', ?), (?, 1, 'assistant', ?), (?, 2, 'user', ?)",
            ("chat-mid-1", head_pad, "chat-mid-1", middle_gold, "chat-mid-1", tail_pad),
        )
        con.execute(
            "INSERT INTO chunks (id, chat_id, idx, text) VALUES (1, ?, 0, ?), (2, ?, 1, ?), (3, ?, 2, ?)",
            ("chat-mid-1", head_pad, "chat-mid-1", middle_gold, "chat-mid-1", tail_pad),
        )
        con.execute(
            "INSERT INTO chunks_fts (rowid, text) VALUES (1, ?), (2, ?), (3, ?)",
            (head_pad, middle_gold, tail_pad),
        )

        # Chat 2: selected by user, has saved summary + message, does NOT match query terms -> fallback
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace, summary, project_name) "
            "VALUES (?, 'claude', ?, '2026-12-21T00:00:00Z', '2026-12-21T01:00:00Z', 1, 'default', ?, ?)",
            (
                "chat-fb-2",
                "Garden Chili Notes",
                "Saved summary: Thai chili and bok choy container potting notes.",
                "Gardening",
            ),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, text) VALUES (?, 0, 'user', ?)",
            ("chat-fb-2", "Remember to water the Thai chilies with Seasol."),
        )
        con.execute(
            "INSERT INTO chunks (id, chat_id, idx, text) VALUES (4, ?, 0, ?)",
            ("chat-fb-2", "Remember to water the Thai chilies with Seasol."),
        )
        con.execute(
            "INSERT INTO chunks_fts (rowid, text) VALUES (4, ?)",
            ("Remember to water the Thai chilies with Seasol.",),
        )
        con.commit()
        con.close()
        srv_mod._bump_rev()
        self.client = TestClient(srv_mod.app)

    def tearDown(self):
        self._db_mod.DB_PATH = self._orig_db_path
        if self._orig_db is None:
            os.environ.pop("CHAT_CONTEXT_DB", None)
        else:
            os.environ["CHAT_CONTEXT_DB"] = self._orig_db
        self._tmp.cleanup()

    def test_targeted_pack_pulls_middle_chunk_and_saved_summaries(self):
        resp = self.client.post(
            "/api/pack",
            json={
                "chat_ids": ["chat-mid-1", "chat-fb-2"],
                "query": "functional atheism labels contradict action",
                "max_chars": 4000,
            },
        )
        self.assertEqual(resp.status_code, 200)
        txt = resp.text
        # Saved summary + middle matching chunk from chat 1 are preserved even under tight budget
        self.assertIn("Saved summary: maps functional atheism and hypocrisy across traditions.", txt)
        self.assertIn("CRITICAL_MIDDLE_SIGNAL", txt)
        self.assertIn("[chat_id: chat-mid-1]", txt)
        # Explicitly selected chat 2 still appears with its saved summary + no-match notice
        self.assertIn("Saved summary: Thai chili and bok choy container potting notes.", txt)
        self.assertIn("[no excerpts matched query", txt)
        self.assertNotIn("Remember to water the Thai chilies with Seasol.", txt)

    def test_chat_ids_only_pack_prepends_saved_summary(self):
        resp = self.client.post(
            "/api/pack",
            json={"chat_ids": ["chat-fb-2"], "max_chars": 2000},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Summary: Saved summary: Thai chili and bok choy container potting notes.", resp.text)
        self.assertIn("Remember to water the Thai chilies with Seasol.", resp.text)

    def test_content_js_related_pack_and_deduped_continue_contract(self):
        js_path = Path(__file__).resolve().parent.parent / "extension" / "chrome_extension" / "content.js"
        src = js_path.read_text(encoding="utf-8")
        # Checkbox-aware bulk pack & live related query helper
        self.assertIn("function getLivePackQuery()", src)
        self.assertIn("const selectedIds = Array.from(selectedChatItems.keys()).filter(Boolean);", src)
        self.assertIn("bulkInsertBtn.textContent = selCount > 0 ? `📥 Insert Pack (${selCount})` : '📥 Insert Context Pack';", src)
        # Duplicate Continue button removed
        self.assertNotIn('data-action="continue"', src)
        self.assertNotIn("'data-action': 'continue'", src)

    def test_waiting_room_isolated_from_live_restarting_state(self):
        import json
        from unittest.mock import patch
        from ctx import self_dev as sd_mod
        from ctx.mcp_server import handle_jsonrpc

        with tempfile.TemporaryDirectory(prefix="ctx_state_iso_") as td:
            fake_state = Path(td) / "server_state.json"
            fake_state.write_text(
                json.dumps({"state": "restarting", "wait": True, "retry": True, "port": 8767}),
                encoding="utf-8",
            )
            orig_state_env = os.environ.get("CHAT_CONTEXT_SERVER_STATE_PATH")
            orig_skip_env = os.environ.get("CHAT_CONTEXT_SKIP_WAITING_ROOM")
            orig_unit_env = os.environ.get("CHAT_CONTEXT_UNITTEST")
            try:
                # 1. Explicit override path still reads the specified state file
                os.environ["CHAT_CONTEXT_SERVER_STATE_PATH"] = str(fake_state)
                os.environ["CHAT_CONTEXT_SKIP_WAITING_ROOM"] = "0"
                os.environ.pop("CHAT_CONTEXT_UNITTEST", None)
                snap = sd_mod.read_server_state()
                self.assertEqual(snap["state"], "restarting")

                # 2. When CHAT_CONTEXT_SKIP_WAITING_ROOM=1 (or CHAT_CONTEXT_UNITTEST=1),
                # wait_for_server_ready bypasses the live restarting state immediately
                os.environ["CHAT_CONTEXT_SKIP_WAITING_ROOM"] = "1"
                with patch("urllib.request.urlopen", side_effect=AssertionError("should not probe live server")):
                    wr = sd_mod.wait_for_server_ready(max_wait_s=0.2, poll_interval_s=0.05)
                self.assertTrue(wr["ok"])
                self.assertEqual(wr["state"], "test_isolated")

                # 3. handle_jsonrpc save_canvas succeeds even while fake state is restarting
                resp = handle_jsonrpc({
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {
                        "name": "save_canvas",
                        "arguments": {"title": "Isolated Doc.md", "content": "# Isolated\n"},
                    },
                })
                payload = json.loads(resp["result"]["content"][0]["text"])
                self.assertTrue(payload["ok"])
                self.assertIn("canvas_id", payload)
            finally:
                for k, v in (
                    ("CHAT_CONTEXT_SERVER_STATE_PATH", orig_state_env),
                    ("CHAT_CONTEXT_SKIP_WAITING_ROOM", orig_skip_env),
                    ("CHAT_CONTEXT_UNITTEST", orig_unit_env),
                ):
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


if __name__ == "__main__":
    unittest.main()

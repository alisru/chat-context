"""Tests for cross-device chat sync freshness checking, out_of_sync flagging, and MCP snapshot push."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ctx import db, server
from ctx.mcp_server import _call_tool
from ctx.sync_status import (
    check_chat_sync,
    list_unsynced_chats,
    mark_chat_synced,
    push_chat_snapshot,
)


class TestCrossDeviceSyncStatus(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db_path = db.DB_PATH
        db.DB_PATH = Path(self._tmp.name) / "test_sync.db"
        db.init_db()
        self.client = TestClient(server.app)

    def tearDown(self):
        db.DB_PATH = self._orig_db_path
        self._tmp.cleanup()

    def test_check_missing_chat_auto_flags_out_of_sync(self):
        con = db.connect()
        try:
            res = check_chat_sync(
                con,
                title="Mobile Idea Session",
                last_turn_snippet="Can we check if this chat is syncing?",
                source="gemini",
                device="mobile",
            )
            self.assertTrue(res["ok"])
            self.assertFalse(res["synced"])
            self.assertEqual(res["status"], "out_of_sync")
            self.assertEqual(res["reason"], "chat_not_found_in_db")

            unsynced = list_unsynced_chats(con)
            self.assertEqual(len(unsynced), 1)
            self.assertEqual(unsynced[0]["title"], "Mobile Idea Session")
            self.assertEqual(unsynced[0]["sync_status"], "out_of_sync")
        finally:
            con.close()

    def test_check_fresh_vs_stale_and_browser_upgrade(self):
        con = db.connect()
        try:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs) VALUES (?, ?, ?, ?, ?, ?)",
                ("gemini-abc123", "gemini", "Control Panel Chat", "2026-12-16T00:00:00Z", "2026-12-16T01:00:00Z", 2),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, 0, 'user', '2026-12-16T00:00:00Z', ?)",
                ("gemini-abc123", "Please wire the antigravity control panel."),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, 1, 'assistant', '2026-12-16T00:01:00Z', ?)",
                ("gemini-abc123", "Done, wired the prototypes."),
            )
            con.commit()

            # Fresh check matches latest turn
            r_fresh = check_chat_sync(
                con,
                chat_id="gemini-abc123",
                last_turn_snippet="Done, wired the prototypes.",
            )
            self.assertTrue(r_fresh["synced"])
            self.assertEqual(r_fresh["status"], "synced")

            # Stale check misses a new mobile turn -> auto-flagged out_of_sync
            r_stale = check_chat_sync(
                con,
                chat_id="gemini-abc123",
                last_turn_snippet="This brand new message was sent from my phone and is not in SQLite yet.",
                device="mobile",
            )
            self.assertFalse(r_stale["synced"])
            self.assertEqual(r_stale["status"], "out_of_sync")
            self.assertEqual(r_stale["reason"], "missing_latest_turn")

            # Push snapshot from mobile stores the missing turn and deduplicates repeats
            r_push = push_chat_snapshot(
                con,
                chat_id="gemini-abc123",
                title="Control Panel Chat",
                messages=[{"role": "user", "text": "This brand new message was sent from my phone and is not in SQLite yet."}],
                summary="User followed up from mobile about sync checking.",
                device="mobile",
            )
            self.assertTrue(r_push["ok"])
            self.assertEqual(r_push["status"], "mcp_snapshot")
            self.assertEqual(r_push["inserted_turns"], 2)

            r_push2 = push_chat_snapshot(
                con,
                chat_id="gemini-abc123",
                title="Control Panel Chat",
                messages=[{"role": "user", "text": "This brand new message was sent from my phone and is not in SQLite yet."}],
                device="mobile",
            )
            self.assertEqual(r_push2["inserted_turns"], 0)

            # Full browser ingest upgrades back to synced
            mark_chat_synced(con, "gemini-abc123", title="Control Panel Chat", source="gemini")
            self.assertEqual(list_unsynced_chats(con), [])
        finally:
            con.close()

    def test_http_and_mcp_sync_chat_endpoints(self):
        r1 = self.client.post("/api/sync/check", json={
            "title": "Phone Thread",
            "last_turn_snippet": "Hello from Android",
            "device": "mobile",
        })
        self.assertEqual(r1.status_code, 200)
        self.assertFalse(r1.json()["synced"])

        r2 = self.client.get("/api/sync/unsynced")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["count"], 1)

        st = self.client.get("/api/control-panel/status").json()
        self.assertEqual(st["unsynced_count"], 1)

        # MCP core umbrella get_chat(mode="sync_push") works seamlessly
        payload = _call_tool("get_chat", {
            "mode": "sync_push",
            "title": "Phone Thread",
            "messages": [{"role": "user", "text": "Hello from Android"}],
            "device": "mobile",
        })
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"], "mcp_snapshot")


if __name__ == "__main__":
    unittest.main()

import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import ctx.db as db
import ctx.mcp_server as mcp_server
import ctx.server as server


class TestScribeSeparateDB(unittest.TestCase):
    def test_scribe_writes_to_separate_db_and_is_queryable(self):
        orig_db = db.DB_PATH
        orig_srv_db = server.DB_PATH
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            main_db = td_path / "chats.sqlite"
            custom_scribe = td_path / "other_drive" / "scribe.sqlite"
            db.DB_PATH = main_db
            server.DB_PATH = main_db
            db.init_db(main_db)

            # Seed one normal chat in main chats.sqlite
            con = db.connect(main_db)
            server.ingest_payload(
                con,
                {
                    "id": "gemini-main-1",
                    "source": "gemini",
                    "title": "Main Gemini Discussion",
                    "url": "https://gemini.google.com/app/main1",
                    "messages": [
                        {"role": "user", "text": "Let's discuss obsidian_quartz_main architecture."},
                        {"role": "assistant", "text": "Sure, here is the main architecture."},
                    ],
                },
            )
            con.commit()
            con.close()

            prev_env = os.environ.get("CHAT_CONTEXT_SCRIBE_DB")
            os.environ["CHAT_CONTEXT_SCRIBE_DB"] = str(custom_scribe)
            try:
                client = TestClient(server.app)

                # 1. Ingest via /api/scribe/ingest
                r = client.post(
                    "/api/scribe/ingest",
                    json={
                        "id": "entry-reddit-1",
                        "site": "reddit",
                        "url": "https://www.reddit.com/r/LocalLLaMA/comments/abc123",
                        "context_title": "LocalLLaMA Thread",
                        "text": "I was talking about obsidian_quartz_scribe quantisation tradeoffs here.",
                        "status": "posted",
                    },
                )
                self.assertEqual(r.status_code, 200, r.text)
                data = r.json()
                self.assertTrue(data["ok"])
                scribe_cid = data["chat_id"]

                # 2. Verify main chats.sqlite has ZERO scribe rows, while custom_scribe has it
                self.assertTrue(custom_scribe.exists())
                m_con = db.connect(main_db)
                self.assertEqual(
                    m_con.execute("SELECT COUNT(*) FROM chats WHERE source='scribe'").fetchone()[0],
                    0,
                )
                m_con.close()

                s_con = db.connect_scribe(init=False)
                self.assertEqual(
                    s_con.execute("SELECT COUNT(*) FROM chats WHERE id=?", (scribe_cid,)).fetchone()[0],
                    1,
                )
                s_con.close()

                # 3. Search via /api/search finds BOTH main and scribed chats seamlessly
                rs = client.get("/api/search", params={"q": "obsidian_quartz_scribe", "mode": "exact"})
                self.assertEqual(rs.status_code, 200)
                hits = rs.json().get("results", [])
                self.assertTrue(any(h.get("chat_id") == scribe_cid for h in hits), hits)

                # 4. MCP search_chats & get_chat work seamlessly across both DBs
                mcp_hits = mcp_server._call_tool("search_chats", {"query": "obsidian_quartz_scribe", "mode": "exact"})
                self.assertTrue(any(h.get("chat_id") == scribe_cid for h in mcp_hits.get("results", [])), mcp_hits)

                mcp_chat = mcp_server._call_tool("get_chat", {"chat_id": scribe_cid})
                self.assertIn("chat", mcp_chat)
                self.assertEqual(mcp_chat["chat"]["id"], scribe_cid)

                # 5. /api/chat/{cid} and /api/chat/{cid}/details serve the scribed chat
                rc = client.get(f"/api/chat/{scribe_cid}")
                self.assertEqual(rc.status_code, 200)
                self.assertEqual(rc.json()["id"], scribe_cid)

                rd = client.get(f"/api/chat/{scribe_cid}/details")
                self.assertEqual(rd.status_code, 200)
                self.assertEqual(rd.json()["chat_id"], scribe_cid)

                # 6. /api/scribe/delete removes from scribe.sqlite
                rdel = client.post("/api/scribe/delete", json={"id": "entry-reddit-1"})
                self.assertEqual(rdel.status_code, 200)
                self.assertTrue(rdel.json().get("deleted"))
            finally:
                if prev_env is None:
                    os.environ.pop("CHAT_CONTEXT_SCRIBE_DB", None)
                else:
                    os.environ["CHAT_CONTEXT_SCRIBE_DB"] = prev_env
                db.DB_PATH = orig_db
                server.DB_PATH = orig_srv_db


if __name__ == "__main__":
    unittest.main()

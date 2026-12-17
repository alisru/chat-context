import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from ctx import db, mcp_server, server


class TestV251CanvasSearch(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.db_path = Path(self._td.name) / "canvas_test.sqlite"
        db.init_db(self.db_path)
        self.con = db.connect(self.db_path)

        self.con.execute(
            "INSERT INTO chats(id, source, title, url, updated) VALUES(?,?,?,?,?)",
            ("chat_1", "gemini", "Welfare Survey Architecture", "https://gemini.google.com/app/abc123", "2026-12-10T10:00:00"),
        )
        self.con.execute(
            "INSERT INTO chats(id, source, title, url, updated) VALUES(?,?,?,?,?)",
            ("chat_2", "claude", "Polytrope Notes", "https://claude.ai/chat/xyz", "2026-12-09T10:00:00"),
        )

        filler = ("<p>General interactive layout grid component rendering state frame buffer.</p>\n" * 400)
        self.con.executemany(
            "INSERT INTO canvases(id, chat_id, title, content, type, updated) VALUES(?,?,?,?,?,?)",
            [
                (
                    "cv_survey",
                    "chat_1",
                    "Body of Society: Community Welfare Survey Engine",
                    filler[:22000] + "\n<!-- deep marker: community welfare survey scoring rubric -->\n" + filler[22000:],
                    "html",
                    "2026-12-10T11:00:00",
                ),
                (
                    "cv_poly",
                    "chat_2",
                    "Polytrope Unresolved Tracking Dashboard",
                    filler[:25000] + "\nconst polytropeConfig = { unresolved: true, version: '2.5.1' };\n" + filler[25000:],
                    "html",
                    "2026-12-09T12:00:00",
                ),
                (
                    "cv_short",
                    "chat_2",
                    "Tiny Draft",
                    "too short",
                    "text",
                    "2026-12-10T12:00:00",
                ),
            ],
        )
        self.con.commit()

    def tearDown(self):
        try:
            self.con.close()
        except Exception:
            pass
        self._td.cleanup()

    def test_01_idx_canvases_updated_exists(self):
        idxs = {
            r[0]
            for r in self.con.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='canvases'"
            ).fetchall()
        }
        self.assertIn("idx_canvases_updated", idxs)

    def test_02_fts_deep_body_and_multiword_match(self):
        hits = server._query_canvases(self.con, q="welfare survey rubric", sort="related", k=20)
        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], "cv_survey")
        self.assertNotIn("cv_short", [h["id"] for h in hits])

        deep = server._query_canvases(self.con, q="polytrope unresolved", sort="related", k=20)
        self.assertGreaterEqual(len(deep), 1)
        self.assertEqual(deep[0]["id"], "cv_poly")

    def test_03_quote_and_punctuation_safety_and_no_hit(self):
        no_hit = server._query_canvases(self.con, q="xyzzynonexistent999", sort="related", k=20)
        self.assertEqual(no_hit, [])

        quoted = server._query_canvases(self.con, q='"polytrope" / C++!', sort="related", k=20)
        self.assertGreaterEqual(len(quoted), 1)
        self.assertEqual(quoted[0]["id"], "cv_poly")

    def test_04_sort_modes_and_http_endpoints(self):
        for mode in ("related", "recent", "title", "size"):
            res = server._query_canvases(self.con, q="", sort=mode, chat_url="https://gemini.google.com/app/abc123", k=10)
            self.assertEqual(len(res), 2, f"Expected 2 non-empty canvases for sort={mode}")

        with patch.object(db, "DB_PATH", self.db_path):
            client = TestClient(server.app)
            r1 = client.post("/api/canvases/query", json={"q": "welfare survey", "sort": "related", "k": 10})
            self.assertEqual(r1.status_code, 200)
            data1 = r1.json()
            self.assertEqual(data1[0]["id"], "cv_survey")

            r2 = client.get("/api/canvases/recent?limit=10")
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(len(r2.json()), 2)

    def test_05_mcp_list_canvases_fts_and_title_fallback(self):
        with patch.object(db, "DB_PATH", self.db_path):
            res_fts = mcp_server._call_tool("list_canvases", {"query": "polytrope", "limit": 10})
            self.assertEqual(len(res_fts), 1)
            self.assertEqual(res_fts[0]["title"], "Polytrope Unresolved Tracking Dashboard")

            res_none = mcp_server._call_tool("list_canvases", {"query": "xyzzynonexistent999", "limit": 10})
            self.assertEqual(res_none, [])


if __name__ == "__main__":
    unittest.main()

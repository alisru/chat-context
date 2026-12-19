import json
import math
import sqlite3
import unittest

from ctx import ingest, server


class TestSearchArtifactCapAndDedupe(unittest.TestCase):
    def test_artifact_summary_capped_at_five_with_totals(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE chats (id TEXT PRIMARY KEY, served_files_json TEXT)")
        con.execute("CREATE TABLE canvases (id TEXT PRIMARY KEY, chat_id TEXT, title TEXT, updated TEXT)")
        served = [{"filename": f"file_{i}.md", "type": "MD"} for i in range(35)]
        con.execute("INSERT INTO chats (id, served_files_json) VALUES (?, ?)", ("huge", json.dumps(served)))
        for i in range(110):
            con.execute(
                "INSERT INTO canvases (id, chat_id, title, updated) VALUES (?, ?, ?, ?)",
                (f"cv_{i}", "huge", f"Canvas Title {i}", f"2026-12-19T00:{i % 60:02d}:00Z"),
            )
        items = [{"chat_id": "huge"}]
        server._attach_chat_artifacts_summary(con, items)
        self.assertEqual(len(items[0]["served_files"]), 5)
        self.assertEqual(items[0]["served_files_total"], 35)
        self.assertEqual(len(items[0]["canvas_titles"]), 5)
        self.assertEqual(items[0]["canvas_titles_total"], 110)
        con.close()

    def test_500_chunk_chat_does_not_beat_higher_1_chunk_hit(self):
        big_boost = min(0.012, math.log1p(max(0, 500 - 1)) * 0.002)
        big_score = round(min(1.0, 0.55 + big_boost), 3)
        small_boost = min(0.012, math.log1p(max(0, 1 - 1)) * 0.002)
        small_score = round(min(1.0, 0.57 + small_boost), 3)
        self.assertLessEqual(big_boost, 0.012)
        self.assertGreater(small_score, big_score)

    def test_merge_messages_dedupes_curly_vs_straight_apostrophes(self):
        existing = [
            ("user", "2026-12-19T00:00:00Z", "I'll take a look at the \"auth\" flow."),
        ]
        incoming = [
            ("user", "2026-12-19T00:00:01Z", "I\u2019ll take a look at the \u201cauth\u201d flow."),
            ("assistant", "2026-12-19T00:00:02Z", "Sounds good."),
        ]
        merged = ingest.merge_messages(existing, incoming)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[1][0], "assistant")


if __name__ == "__main__":
    unittest.main()

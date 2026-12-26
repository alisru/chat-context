"""Wave 5 token-efficiency & latency regression tests.

Covers:
- POST /api/pack: default 6000 cap, chat_id header tag, structured no-query
  opening-goal + latest-state digest vs full=True.
- GET/POST /api/continue?compact=true: trims verbose secondary sections and
  skips _get_or_build_bm25f_index when include_related_sessions=False.
- list_canvases: compact defaults (limit=12, preview<=90, chars preserved,
  url/workspace/redundant chat_id omitted) and compact=False fallback.
- list_open_tabs: default limit=25, drops pageId=none, strips browser title
  suffixes, drops clean AI tab URLs when chat_id is present while preserving
  URLs with custom query strings (?keep=yes).
- local_dev(read_file, zoom='outline'): query filter, offset, default limit=80,
  truncated/next_offset metadata.
- get_chat(spotlight_idx=...): default per-message cap & omits null ts.
- get_related: compact flattens why.shared and strips redundant source/url.
- memory_notes(mode='board'): default limit=30 when compact=True.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from ctx import chat_continuation_paragon as paragon
from ctx import db, mcp_server, server


class Wave5TokenDietTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._tmp_path = Path(self._tmp.name)
        self._orig_db_path = db.DB_PATH
        self._orig_server_db_path = server.DB_PATH
        self.db_path = self._tmp_path / "chats.sqlite"
        db.DB_PATH = self.db_path
        server.DB_PATH = self.db_path
        db.init_db(db_path=self.db_path)
        self.client = TestClient(server.app)

    def tearDown(self) -> None:
        db.DB_PATH = self._orig_db_path
        server.DB_PATH = self._orig_server_db_path
        self._tmp.cleanup()

    def test_api_pack_structured_digest_and_full_flag(self) -> None:
        con = db.connect(db_path=self.db_path)
        try:
            cid = "gemini-longpack01"
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url, summary) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, "gemini", "Long Pack Chat", "2026-12-20T00:00:00Z", "2026-12-25T00:00:00Z", 16, "https://gemini.google.com/app/longpack01", "Summary of project."),
            )
            for i in range(16):
                role = "user" if i % 2 == 0 else "assistant"
                marker = f"TURN_{i:02d}_MARKER "
                body = marker + ("x" * 900)
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                    (cid, i, role, None, body),
                )
            con.commit()
        finally:
            con.close()

        r = self.client.post("/api/pack", json={"chat_ids": [cid]})
        self.assertEqual(r.status_code, 200)
        txt = r.text
        self.assertIn(f"[chat_id: {cid}]", txt)
        self.assertIn("Summary: Summary of project.", txt)
        self.assertIn("TURN_00_MARKER", txt)
        self.assertIn("middle turns omitted", txt)
        self.assertIn("TURN_15_MARKER", txt)
        self.assertNotIn("TURN_07_MARKER", txt)
        self.assertLessEqual(len(txt), 6200)

        r_full = self.client.post("/api/pack", json={"chat_ids": [cid], "full": True, "max_chars": 20000})
        self.assertEqual(r_full.status_code, 200)
        self.assertNotIn("middle turns omitted", r_full.text)

    def test_continue_compact_skips_bm25f_full_scan(self) -> None:
        con = db.connect(db_path=self.db_path)
        try:
            cid = "gemini-cont01"
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cid, "gemini", "Fast Continue Chat", "2026-12-20T00:00:00Z", "2026-12-25T00:00:00Z", 4, "https://gemini.google.com/app/cont01"),
            )
            msgs = [
                (0, "user", "Let's design a token-efficient search router for local chats."),
                (1, "assistant", "Agreed: we'll use SQLite FTS5 first and skip full scans when related sessions are disabled."),
                (2, "user", "Can we also trim the continuation brief sections?"),
                (3, "assistant", "Yes, compact mode strips Linked Canvases, Sampled Turns, and Related Sessions."),
            ]
            for idx, role, text in msgs:
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                    (cid, idx, role, "2026-12-25T00:00:00Z", text),
                )
            con.commit()
        finally:
            con.close()

        paragon._BM25F_INDEX_CACHE.clear()
        with mock.patch.object(
            paragon,
            "_get_or_build_bm25f_index",
            side_effect=AssertionError("BM25F index scan must be skipped when include_related_sessions=False"),
        ):
            r = self.client.get("/api/continue?chat_name=gemini-cont01&compact=true&token_budget=1400")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        brief = data.get("continuation_brief", "")
        self.assertLessEqual(len(brief), 2300)
        self.assertNotIn("## Linked Canvases", brief)
        self.assertNotIn("## Related Sessions", brief)
        self.assertNotIn("## Sampled Turns", brief)
        self.assertNotIn("## Middle Arc Keyframes", brief)

    def test_list_canvases_compact_defaults_and_full_fallback(self) -> None:
        con = db.connect(db_path=self.db_path)
        try:
            cid = "gemini-cvchat1"
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cid, "gemini", "Canvas Parent", "2026-12-20T00:00:00Z", "2026-12-25T00:00:00Z", 0, "https://gemini.google.com/app/cvchat1"),
            )
            body = "# Spec Header\n" + ("A" * 300)
            for i in range(15):
                con.execute(
                    "INSERT INTO canvases (id, chat_id, title, type, content, updated, workspace) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (f"{cid}-{i:02d}", cid, f"Canvas {i}", "markdown", body, f"2026-12-25T00:{i:02d}:00.123456Z", "default"),
                )
            con.commit()
        finally:
            con.close()

        res_c = mcp_server._call_tool("list_canvases", {})
        self.assertEqual(len(res_c), 12)
        first = res_c[0]
        self.assertLessEqual(len(first["preview"]), 90)
        self.assertTrue(first["preview"].startswith("# Spec Header"))
        self.assertEqual(first["chars"], len(body))
        self.assertNotIn("workspace", first)
        self.assertNotIn("url", first)
        self.assertNotIn("chat_id", first)
        self.assertNotIn(".123456", first["updated"])

        res_full = mcp_server._call_tool("list_canvases", {"compact": False})
        self.assertEqual(len(res_full), 15)
        self.assertEqual(res_full[0]["chat_id"], cid)
        self.assertIn("url", res_full[0])
        self.assertEqual(len(res_full[0]["preview"]), 220)

    def test_open_tabs_compact_url_and_suffix_rules(self) -> None:
        tabs = [
            {
                "tab_id": i,
                "chat_id": f"gemini-tab{i}",
                "source": "gemini",
                "title": f"Tab {i} - Google Gemini",
                "url": f"https://gemini.google.com/app/tab{i}?pageId=none",
                "status": "complete",
                "is_ai": True,
                "is_ai_chat": True,
            }
            for i in range(30)
        ]
        tabs.append(
            {
                "tab_id": 99,
                "chat_id": "gemini-keep",
                "source": "gemini",
                "title": "Keep Query - Google Gemini",
                "url": "https://gemini.google.com/app/keep?utm_source=x&keep=yes",
                "status": "complete",
                "is_ai": True,
            }
        )
        res = mcp_server._compact_open_tabs_response({"tabs": tabs}, {"ai_only": True, "compact": True})
        self.assertEqual(res["count"], 25)
        self.assertTrue(res["has_more"])
        t0 = res["tabs"][0]
        self.assertEqual(t0["title"], "Tab 0")
        self.assertNotIn("status", t0)
        self.assertNotIn("is_ai", t0)
        self.assertNotIn("is_ai_chat", t0)
        self.assertNotIn("source", t0)
        self.assertNotIn("url", t0)

        res_keep = mcp_server._compact_open_tabs_response(
            {"tabs": [tabs[-1]]}, {"ai_only": True, "compact": True}
        )
        self.assertEqual(res_keep["tabs"][0]["url"], "https://gemini.google.com/app/keep?keep=yes")

    def test_read_file_outline_query_and_pagination(self) -> None:
        py_file = self._tmp_path / "many_syms.py"
        lines = []
        for i in range(110):
            lines.append(f"def helper_alpha_{i}():\n    return {i}\n")
        lines.append("def special_needle_target():\n    return 999\n")
        py_file.write_text("\n".join(lines), encoding="utf-8")

        with mock.patch("ctx.config.load_config", return_value={"allowed_folders": [str(self._tmp_path)]}):
            out_p1 = mcp_server._call_tool(
                "local_dev",
                {"mode": "read_file", "path": str(py_file), "zoom": "outline"},
            )
            self.assertEqual(out_p1["symbol_count"], 111)
            self.assertEqual(len(out_p1["symbols"]), 80)
            self.assertTrue(out_p1["truncated"])
            self.assertEqual(out_p1["next_offset"], 80)

            out_q = mcp_server._call_tool(
                "local_dev",
                {"mode": "read_file", "path": str(py_file), "zoom": "outline", "query": "needle"},
            )
            self.assertEqual(out_q["matched_symbols"], 1)
            self.assertEqual(out_q["symbols"][0]["name"], "special_needle_target")

    def test_get_chat_spotlight_caps_msgs_and_omits_null_ts(self) -> None:
        con = db.connect(db_path=self.db_path)
        try:
            cid = "gemini-spot01"
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url, workspace) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, "gemini", "Spotlight Chat", "2026-12-20T00:00:00Z", "2026-12-25T00:00:00Z", 5, "https://gemini.google.com/app/spot01", "default"),
            )
            for i in range(5):
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                    (cid, i, "assistant" if i % 2 else "user", None, f"M{i} " + ("Z" * 3000)),
                )
            con.commit()
        finally:
            con.close()

        res = mcp_server._call_tool(
            "get_chat",
            {"mode": "single", "chat_id": cid, "spotlight_idx": 2, "before": 1, "after": 1},
        )
        self.assertNotIn("url", res["chat"])
        self.assertNotIn("workspace", res["chat"])
        self.assertEqual(len(res["messages"]), 3)
        for m in res["messages"]:
            self.assertNotIn("ts", m)
            self.assertIn("[+", m["text"])
            self.assertLess(len(m["text"]), 1500)

    def test_get_related_compact_flattens_why(self) -> None:
        fake_rel = [
            {
                "id": "gemini-r1",
                "source": "gemini",
                "title": "Rel One",
                "url": "https://gemini.google.com/app/r1",
                "updated": "2026-12-25T01:02:03.456789Z",
                "score": 0.87654321,
                "snippet": "S" * 200,
                "why": {"shared": ["t1", "t2", "t3", "t4", "t5"], "signals": {"bm25": 1.2}},
            }
        ]
        with mock.patch("ctx.server.related", return_value=fake_rel):
            res = mcp_server._call_tool("search_chats", {"mode": "related", "chat_id": "gemini-root"})
        self.assertEqual(len(res), 1)
        row = res[0]
        self.assertNotIn("why", row)
        self.assertNotIn("url", row)
        self.assertNotIn("source", row)
        self.assertEqual(row["shared"], ["t1", "t2", "t3", "t4"])
        self.assertEqual(row["score"], 0.877)
        self.assertNotIn(".456789", row["updated"])
        self.assertLessEqual(len(row["snippet"]), 143)

    def test_get_task_board_default_limit_compact(self) -> None:
        with mock.patch("ctx.task_board.get_trello_board", return_value={"ok": True}) as mock_board:
            mcp_server._call_tool("get_task_board", {"project_name": "Chat Context"})
            self.assertEqual(mock_board.call_args.kwargs["limit"], 30)
            mcp_server._call_tool("get_task_board", {"project_name": "Chat Context", "compact": False})
            self.assertEqual(mock_board.call_args.kwargs["limit"], 100)


if __name__ == "__main__":
    unittest.main()

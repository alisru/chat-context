"""Tests for unified AI export ingestion (Google Takeout, Claude, ChatGPT — single file & mixed folder)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from ctx.db import connect, init_db
from ctx.importers import import_archive_path, import_chatgpt_export


def _make_db(td: str) -> sqlite3.Connection:
    db_p = Path(td) / "test.sqlite"
    init_db(db_path=db_p)
    return connect(db_path=db_p)


def _sample_chatgpt_export() -> list[dict]:
    return [
        {
            "id": "gpt-conv-001",
            "title": "ChatGPT Architecture Thread",
            "create_time": 1734000000.0,
            "update_time": 1734000600.0,
            "current_node": "n3",
            "mapping": {
                "n0": {"id": "n0", "parent": None, "children": ["n1"], "message": None},
                "n1": {
                    "id": "n1",
                    "parent": "n0",
                    "children": ["n2"],
                    "message": {
                        "author": {"role": "system"},
                        "create_time": 1734000000.0,
                        "content": {"content_type": "text", "parts": ["You are ChatGPT."]},
                    },
                },
                "n2": {
                    "id": "n2",
                    "parent": "n1",
                    "children": ["n3"],
                    "message": {
                        "author": {"role": "user"},
                        "create_time": 1734000100.0,
                        "content": {"content_type": "text", "parts": ["Explain SQLite WAL mode vs rollback journal."]},
                    },
                },
                "n3": {
                    "id": "n3",
                    "parent": "n2",
                    "children": [],
                    "message": {
                        "author": {"role": "assistant"},
                        "create_time": 1734000200.0,
                        "content": {"content_type": "text", "parts": ["SQLite WAL allows concurrent readers during writes."]},
                    },
                },
            },
        }
    ]


def _sample_claude_export() -> list[dict]:
    return [
        {
            "uuid": "11111111-2222-3333-4444-555555555555",
            "name": "Claude Export Thread",
            "created_at": "2026-12-10T01:00:00Z",
            "updated_at": "2026-12-10T01:10:00Z",
            "chat_messages": [
                {"sender": "human", "text": "Draft a short vector search spec.", "created_at": "2026-12-10T01:00:00Z"},
                {
                    "sender": "assistant",
                    "text": "Here is the vector search spec.",
                    "created_at": "2026-12-10T01:05:00Z",
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "artifacts",
                            "input": {
                                "title": "Vector Spec Canvas",
                                "content": "Detailed 74 B/v PDX vector search specification. " * 10,
                            },
                        }
                    ],
                },
            ],
        }
    ]


def _sample_takeout_json() -> list[dict]:
    return [
        {
            "header": "Gemini Apps",
            "title": "Prompted How does C-SIMD POPCNT speed up binary tail search?",
            "time": "2026-12-12T04:00:00.000Z",
            "products": ["Gemini Apps"],
            "safeHtmlItem": [
                {"html": "<p>Hardware POPCNT counts 64 bits per cycle, cutting tail latency by 3x.</p>"}
            ],
        }
    ]


class TestExportImporters(unittest.TestCase):
    def test_single_chatgpt_zip_import(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_gpt_") as td:
            con = _make_db(td)
            try:
                zp = Path(td) / "chatgpt_export.zip"
                with zipfile.ZipFile(zp, "w") as zf:
                    zf.writestr("conversations.json", json.dumps(_sample_chatgpt_export()))

                res = import_chatgpt_export(zp, con=con)
                self.assertTrue(res["ok"])
                self.assertEqual(res["imported"], 1)

                row = con.execute("SELECT id, source, title, url FROM chats WHERE id='chatgpt-gpt-conv-001'").fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["source"], "chatgpt")
                self.assertEqual(row["title"], "ChatGPT Architecture Thread")
                self.assertEqual(row["url"], "https://chatgpt.com/c/gpt-conv-001")

                msgs = con.execute("SELECT role, text FROM messages WHERE chat_id='chatgpt-gpt-conv-001' ORDER BY idx").fetchall()
                self.assertEqual(len(msgs), 2)
                self.assertEqual(msgs[0]["role"], "user")
                self.assertEqual(msgs[1]["role"], "assistant")
            finally:
                con.close()

    def test_mixed_single_folder_auto_ingests_all_three_platforms(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ctx_mixed_") as td:
            con = _make_db(td)
            try:
                root = Path(td)
                # 1. ChatGPT ZIP
                with zipfile.ZipFile(root / "openai_export.zip", "w") as zf:
                    zf.writestr("conversations.json", json.dumps(_sample_chatgpt_export()))
                # 2. Claude ZIP
                with zipfile.ZipFile(root / "claude_data.zip", "w") as zf:
                    zf.writestr("conversations.json", json.dumps(_sample_claude_export()))
                # 3. Google Takeout ZIP (nested path!)
                with zipfile.ZipFile(root / "takeout_gemini.zip", "w") as zf:
                    zf.writestr("Takeout/My Activity/Gemini Apps/MyActivity.json", json.dumps(_sample_takeout_json()))

                res = import_archive_path(root, con=con)
                self.assertTrue(res["ok"])
                self.assertTrue(res["is_folder"])
                self.assertEqual(res["files_scanned"], 3)
                self.assertGreaterEqual(res["imported_chats"], 3)
                self.assertGreaterEqual(res["canvases_found"], 1)
                self.assertIn("chatgpt_export", res["by_format"])
                self.assertIn("claude_export", res["by_format"])
                self.assertIn("google_takeout", res["by_format"])

                sources = {r[0] for r in con.execute("SELECT DISTINCT source FROM chats").fetchall()}
                self.assertTrue({"chatgpt", "claude", "gemini"}.issubset(sources))
            finally:
                con.close()



    def test_upload_endpoint_multipart_without_python_multipart(self):
        from fastapi.testclient import TestClient
        from ctx import server
        from ctx.db import connect, init_db

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "upload_test.sqlite"
            init_db(db_path)
            con = connect(db_path)

            orig_override = server.app.dependency_overrides.copy()
            server.app.dependency_overrides[server.get_con] = lambda: con
            try:
                client = TestClient(server.app)
                gpt_payload = json.dumps([
                    {
                        "id": "gpt-upload-1",
                        "title": "Uploaded ChatGPT Thread",
                        "create_time": 1735689600,
                        "update_time": 1735689700,
                        "mapping": {
                            "n1": {
                                "id": "n1",
                                "parent": None,
                                "children": ["n2"],
                                "message": {
                                    "author": {"role": "user"},
                                    "create_time": 1735689601,
                                    "content": {"content_type": "text", "parts": ["Hello upload test"]},
                                },
                            },
                            "n2": {
                                "id": "n2",
                                "parent": "n1",
                                "children": [],
                                "message": {
                                    "author": {"role": "assistant"},
                                    "create_time": 1735689605,
                                    "content": {"content_type": "text", "parts": ["Uploaded cleanly without python-multipart!"]},
                                },
                            },
                        },
                    }
                ]).encode("utf-8")
                resp = client.post(
                    "/api/import/upload?workspace=default&semantic_split=false",
                    files=[("files", ("exports/chatgpt/conversations.json", gpt_payload, "application/json"))],
                )
                self.assertEqual(resp.status_code, 200, resp.text)
                data = resp.json()
                self.assertGreaterEqual(data.get("imported_chats", 0), 1)
            finally:
                server.app.dependency_overrides = orig_override
                con.close()


if __name__ == "__main__":
    unittest.main()

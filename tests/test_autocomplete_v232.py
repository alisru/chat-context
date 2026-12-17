import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ctx import db, server


ROOT = Path(__file__).resolve().parent.parent


class TestLeanCleanupV240(unittest.TestCase):
    def test_recall_endpoints_removed_and_search_chunk_index_healthy(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "clean_v240.sqlite"
            db.init_db(db_path)
            con = db.connect(db_path)
            try:
                con.execute(
                    "INSERT INTO chats (id, source, title, started, updated, url, n_msgs) VALUES (?,?,?,?,?,?,?)",
                    (
                        "chat-clean-1",
                        "gemini",
                        "Peek Explorer Spatial Workspace",
                        "2026-10-01T10:00:00Z",
                        "2026-10-01T11:00:00Z",
                        "https://gemini.google.com/app/clean1",
                        4,
                    ),
                )
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?,?,?,?,?)",
                    (
                        "chat-clean-1",
                        0,
                        "user",
                        "2026-10-01T10:00:00Z",
                        "Let's refine the Peek Explorer Electron spatial file manager and integrated Git panel.",
                    ),
                )
                con.execute(
                    "INSERT INTO chunks (chat_id, idx, text) VALUES (?,?,?)",
                    (
                        "chat-clean-1",
                        0,
                        "Peek Explorer Electron spatial file manager and integrated Git panel.",
                    ),
                )
                con.commit()
            finally:
                con.close()

            orig_srv_db = server.DB_PATH
            orig_db_db = db.DB_PATH
            orig_ci = server._chunk_index
            try:
                server.DB_PATH = db_path
                db.DB_PATH = db_path
                server._chunk_index = (0, None, None, None, None)
                client = TestClient(server.app)

                # Core search works cleanly (HTTP 200 JSON, no 5-tuple unpack crash)
                r_search = client.get("/api/search?q=Peek+Explorer")
                self.assertEqual(r_search.status_code, 200)
                body = r_search.json()
                hits = body if isinstance(body, list) else (body.get("hits") or body.get("results") or [])
                self.assertTrue(any((h.get("chat_id") or h.get("id")) == "chat-clean-1" for h in hits), f"Unexpected /api/search body: {body}")

                # Removed Whisper / Autocomplete / Dossier endpoints return 404
                for method, path in [
                    ("post", "/api/recall/whisper"),
                    ("get", "/api/recall/whisper"),
                    ("post", "/api/recall/autocomplete"),
                    ("get", "/api/recall/autocomplete"),
                    ("post", "/api/recall/dossier"),
                    ("get", "/api/recall/dossier"),
                ]:
                    resp = getattr(client, method)(path)
                    self.assertEqual(resp.status_code, 404, f"Expected 404 for {method.upper()} {path}")
            finally:
                server.DB_PATH = orig_srv_db
                db.DB_PATH = orig_db_db
                server._chunk_index = orig_ci

    def test_extension_stripped_of_whisper_and_bracket_bloat(self):
        ext_dir = ROOT / "extension" / "chrome_extension"
        content_js = (ext_dir / "content.js").read_text(encoding="utf-8")
        bg_js = (ext_dir / "background.js").read_text(encoding="utf-8")
        popup_html = (ext_dir / "popup.html").read_text(encoding="utf-8")
        popup_js = (ext_dir / "popup.js").read_text(encoding="utf-8")

        for forbidden in ["cc-whisper-tray", "findBracketTrigger", "handleComposerInput", "PULL_CONCEPT_DOSSIER", "AUTOCOMPLETE_CONCEPTS", "WHISPER_RECALL"]:
            self.assertNotIn(forbidden, content_js)
            self.assertNotIn(forbidden, bg_js)
        for forbidden in ["opt-whisper", "opt-autocomplete", "Passive Whisper"]:
            self.assertNotIn(forbidden, popup_html)
            self.assertNotIn(forbidden, popup_js)

        ui_html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Copy Full Chat", ui_html)
        self.assertIn("Copy MCP Pointer", ui_html)


if __name__ == "__main__":
    unittest.main()

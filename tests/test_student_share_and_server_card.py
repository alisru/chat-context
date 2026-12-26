import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from ctx import mcp_server, server, share_comments, share_keys
from ctx.db import connect, init_db


class TestStudentShareAndServerCard(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.db_path = self.root / "student_test.sqlite"
        self.keys_path = self.root / "share_keys.json"
        init_db(self.db_path)
        self.con = connect(self.db_path)
        self.con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("chat-1", "gemini", "Lesson 1", "2026-12-23T00:00:00Z", "2026-12-23T01:00:00Z", 1, "default"),
        )
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("cv_lesson", "chat-1", "Lesson 1 Notes", "# Lesson 1\nIntro content.", "markdown", "", "default", "2026-12-23T01:00:00Z"),
        )
        self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("cv_hidden", "chat-1", "Teacher Key", "# Answers", "markdown", "", "default", "2026-12-23T01:05:00Z"),
        )
        self.con.commit()

        self._orig_keys_path = share_keys.SHARE_KEYS_PATH
        share_keys.SHARE_KEYS_PATH = self.keys_path
        self._orig_overrides = server.app.dependency_overrides.copy()
        server.app.dependency_overrides[server.get_con] = lambda: self.con
        self.client = TestClient(server.app)

    def tearDown(self):
        share_keys.SHARE_KEYS_PATH = self._orig_keys_path
        server.app.dependency_overrides = self._orig_overrides
        self.con.close()
        self.td.cleanup()

    def test_server_json_and_mcp_initialize_metadata(self):
        repo_root = Path(__file__).resolve().parent.parent
        sj = json.loads((repo_root / "server.json").read_text(encoding="utf-8"))
        self.assertEqual(sj["$schema"], "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json")
        self.assertEqual(sj["version"], (repo_root / "VERSION").read_text(encoding="utf-8").strip())
        self.assertEqual(sj["title"], "Chat Context")
        self.assertLessEqual(len(sj["description"]), 100)
        self.assertGreaterEqual(len(sj["icons"]), 2)
        self.assertEqual(sj["icons"][0]["sizes"], ["128x128"])

        req = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}
        for resp in (
            mcp_server.handle_jsonrpc(req),
            mcp_server.handle_readonly_jsonrpc(req, {"scopes": ["canvases"]}),
            mcp_server.handle_scoped_jsonrpc(req, "chats"),
        ):
            info = resp["result"]["serverInfo"]
            self.assertIn("title", info)
            self.assertIn("description", info)
            self.assertIn("websiteUrl", info)
            self.assertIn("icons", info)
            self.assertTrue(resp["result"]["instructions"])

    def test_well_known_server_card_unauthenticated(self):
        for path in (
            "/.well-known/mcp.json",
            "/.well-known/mcp/server-card.json",
            "/.well-known/mcp/server-cards.json",
        ):
            # Simulate remote request via X-Forwarded-Proto header (no auth token)
            r = self.client.get(path, headers={"x-forwarded-proto": "https", "x-forwarded-host": "example.test"})
            self.assertEqual(r.status_code, 200, path)
            card = r.json()
            self.assertEqual(card["name"], "io.github.alisru/chat-context")
            self.assertEqual(card["title"], "Chat Context")
            self.assertNotIn("tools", card)
            self.assertEqual(card["remotes"][0]["url"], "https://example.test/mcp")
            self.assertEqual(
                card["icons"][0]["src"],
                "https://raw.githubusercontent.com/alisru/chat-context/main/ui/icon.png",
            )
            self.assertEqual(
                card["icons"][1]["src"],
                "https://raw.githubusercontent.com/alisru/chat-context/main/ui/icon.svg",
            )

            r_head = self.client.head(path, headers={"x-forwarded-proto": "https", "x-forwarded-host": "example.test"})
            self.assertEqual(r_head.status_code, 200, path)

    def test_student_mode_comments_scoping_and_rename(self):
        ro_key = share_keys.create_share_key(
            label="Plain Read-Only",
            scopes=["canvases"],
            canvas_ids=["cv_lesson"],
            student_mode=False,
            store_path=self.keys_path,
        )
        # Plain read-only link cannot POST comments
        r_blocked = self.client.post(
            f"/api/public/comments?token={ro_key['token']}",
            json={"body": "Should fail"},
        )
        self.assertEqual(r_blocked.status_code, 403)

        st_key = share_keys.create_share_key(
            label="Alex Link",
            student_name="Alex Chen",
            scopes=["canvases"],
            canvas_ids=["cv_lesson"],
            student_mode=True,
            max_comments_per_hour=5,
            max_comments_per_day=10,
            store_path=self.keys_path,
        )
        tok = st_key["token"]

        # Info endpoint reports student mode and locked name
        info = self.client.get(f"/api/public/info?token={tok}").json()
        self.assertTrue(info["student_mode"])
        self.assertEqual(info["student_name"], "Alex Chen")
        self.assertTrue(info["form_token"])

        # Cannot spoof author name or target private unscoped canvas
        r_hidden = self.client.post(
            f"/api/public/comments?token={tok}",
            json={"canvas_id": "cv_hidden", "body": "Trying private canvas"},
        )
        self.assertEqual(r_hidden.status_code, 404)

        # Student cannot hit admin endpoints
        self.assertEqual(
            self.client.get("/api/share-comments", headers={"Authorization": f"Bearer {tok}"}).status_code,
            403,
        )

        # Post general question (author_name stays Alex Chen even if body sends spoofed name)
        with patch.object(share_comments, "COOLDOWN_SECONDS", 0.0):
            r_gen = self.client.post(
                f"/api/public/comments?token={tok}",
                json={
                    "kind": "question",
                    "body": "When is assignment 1 due?",
                    "author_name": "Evil Spoofer",
                },
            )
            self.assertEqual(r_gen.status_code, 201, r_gen.text)
            c_gen = r_gen.json()["comment"]
            self.assertEqual(c_gen["author_name"], "Alex Chen")
            self.assertEqual(c_gen["canvas_id"], "")

            # Post canvas-specific comment
            r_cv = self.client.post(
                f"/api/public/comments?token={tok}",
                json={
                    "canvas_id": "cv_lesson",
                    "kind": "comment",
                    "section_ref": "Section 2",
                    "body": "This example really helped.",
                },
            )
            self.assertEqual(r_cv.status_code, 201, r_cv.text)
            c_cv = r_cv.json()["comment"]
            self.assertEqual(c_cv["canvas_id"], "cv_lesson")
            self.assertEqual(c_cv["canvas_title"], "Lesson 1 Notes")

        # Duplicate within 24h rejected with 409
        with patch.object(share_comments, "COOLDOWN_SECONDS", 0.0):
            r_dup = self.client.post(
                f"/api/public/comments?token={tok}",
                json={"kind": "question", "body": "When is assignment 1 due?"},
            )
            self.assertEqual(r_dup.status_code, 409)

        # Separate student link cannot see Alex's comments
        other_key = share_keys.create_share_key(
            label="Sam Link",
            scopes=["canvases"],
            canvas_ids=["cv_lesson"],
            student_mode=True,
            store_path=self.keys_path,
        )
        other_list = self.client.get(f"/api/public/comments?token={other_key['token']}").json()
        self.assertEqual(other_list["count"], 0)

        # Owner replies and student sees the reply
        r_rep = self.client.post(
            f"/api/share-comments/{c_gen['id']}/reply",
            json={"reply": "Due next Friday!", "status": "answered"},
        )
        self.assertEqual(r_rep.status_code, 200)
        alex_gen = self.client.get(f"/api/public/comments?token={tok}&canvas_id=__general__").json()
        self.assertEqual(alex_gen["comments"][0]["owner_reply"], "Due next Friday!")
        self.assertEqual(alex_gen["comments"][0]["status"], "answered")

        # Owner can rename share link and pause comments without changing token URL
        r_patch = self.client.patch(
            f"/api/share-keys/{st_key['id']}",
            json={"label": "Alex (Updated)", "student_name": "Alex C.", "comments_paused": True},
        )
        self.assertEqual(r_patch.status_code, 200)
        self.assertEqual(r_patch.json()["key"]["effective_author_name"], "Alex C.")
        r_paused = self.client.post(
            f"/api/public/comments?token={tok}",
            json={"body": "Should be paused now"},
        )
        self.assertEqual(r_paused.status_code, 403)

    def test_spam_protection_layers(self):
        st_key = share_keys.create_share_key(
            label="Spam Test Student",
            scopes=["canvases"],
            student_mode=True,
            max_comments_per_hour=2,
            max_comments_per_day=5,
            store_path=self.keys_path,
        )
        tok = st_key["token"]

        # 1. Honeypot triggered -> 400
        r_hp = self.client.post(
            f"/api/public/comments?token={tok}",
            json={"body": "Normal text here", "website": "https://bot.spam"},
        )
        self.assertEqual(r_hp.status_code, 400)

        # 2. Form token submitted too quickly (< 2s) -> 429
        fresh_tok = share_comments.make_form_token(st_key["id"], server.API_TOKEN, now_ts=int(time.time()))
        r_fast = self.client.post(
            f"/api/public/comments?token={tok}",
            json={"body": "Fast bot submission", "form_token": fresh_tok},
        )
        self.assertEqual(r_fast.status_code, 429)

        # 3. Repeated-char spam -> 400
        r_rep = self.client.post(
            f"/api/public/comments?token={tok}",
            json={"body": "aaaaaaaaaaaaaaaaaaaa"},
        )
        self.assertEqual(r_rep.status_code, 400)

        # 4. Valid post succeeds, immediate second post hits cooldown -> 429
        r_ok = self.client.post(
            f"/api/public/comments?token={tok}",
            json={"body": "First legitimate question"},
        )
        self.assertEqual(r_ok.status_code, 201)
        r_cd = self.client.post(
            f"/api/public/comments?token={tok}",
            json={"body": "Second too soon"},
        )
        self.assertEqual(r_cd.status_code, 429)

        # 5. Many links (> 2 URLs) auto-flagged as spam and excluded from open list
        with patch.object(share_comments, "COOLDOWN_SECONDS", 0.0):
            r_links = self.client.post(
                f"/api/public/comments?token={tok}",
                json={"body": "Check https://a.test https://b.test https://c.test now"},
            )
            self.assertEqual(r_links.status_code, 201)
            self.assertTrue(r_links.json()["flagged_for_review"])
            self.assertEqual(r_links.json()["comment"]["status"], "spam")

            # 6. Hourly cap (2/hr) now hit -> 429
            r_cap = self.client.post(
                f"/api/public/comments?token={tok}",
                json={"body": "Third message over hourly cap"},
            )
            self.assertEqual(r_cap.status_code, 429)

        # Student sees only non-spam; owner sees spam when filtered
        pub = self.client.get(f"/api/public/comments?token={tok}").json()
        self.assertEqual(pub["count"], 1)
        spam_inbox = self.client.get("/api/share-comments?status=spam").json()
        self.assertEqual(spam_inbox["count"], 1)
        self.assertEqual(spam_inbox["comments"][0]["flag_reason"], "too_many_links")


if __name__ == "__main__":
    unittest.main()

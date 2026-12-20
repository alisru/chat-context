import base64
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

# Valid 1x1 red PNG
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class TestMediaStoreAndStorage(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        self.db_path = self.data_dir / "chats.sqlite"

        self._orig_db = os.environ.get("CHAT_CONTEXT_DB")
        self._orig_data = os.environ.get("CHAT_CONTEXT_DATA_DIR")
        os.environ["CHAT_CONTEXT_DB"] = str(self.db_path)
        os.environ["CHAT_CONTEXT_DATA_DIR"] = str(self.data_dir)

        from ctx import db as db_mod
        db_mod.DB_PATH = self.db_path
        db_mod.init_db(self.db_path)

        from ctx import server as srv_mod
        self.client = TestClient(srv_mod.app)

    def tearDown(self):
        if self._orig_db is None:
            os.environ.pop("CHAT_CONTEXT_DB", None)
        else:
            os.environ["CHAT_CONTEXT_DB"] = self._orig_db
        if self._orig_data is None:
            os.environ.pop("CHAT_CONTEXT_DATA_DIR", None)
        else:
            os.environ["CHAT_CONTEXT_DATA_DIR"] = self._orig_data
        self._tmp.cleanup()

    def test_original_format_upload_dedup_stats_and_prune(self):
        # Media manager UI renders
        r_ui = self.client.get("/media")
        self.assertEqual(r_ui.status_code, 200)
        self.assertIn("In-App Image Converter", r_ui.text)

        # Upload PNG (default mode = original)
        b64 = base64.b64encode(TINY_PNG).decode("ascii")
        r1 = self.client.post("/api/media/upload", json={
            "chat_id": "gemini-img-test",
            "role": "assistant",
            "alt_text": "Red pixel",
            "data_b64": f"data:image/png;base64,{b64}",
        })
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertTrue(d1["ok"])
        self.assertEqual(d1["mime_type"], "image/png")
        self.assertEqual(d1["ext"], ".png")
        mid = d1["id"]

        # Duplicate upload keeps same SHA-256 id and single file on disk
        r2 = self.client.post("/api/media/upload", json={
            "chat_id": "gemini-img-test-2",
            "role": "assistant",
            "data_b64": b64,
        })
        self.assertEqual(r2.json()["id"], mid)

        # Both chats see the deduplicated image via media_chat_links
        c1_media = self.client.get("/api/media?chat_id=gemini-img-test").json()["items"]
        c2_media = self.client.get("/api/media?chat_id=gemini-img-test-2").json()["items"]
        self.assertEqual([it["id"] for it in c1_media], [mid])
        self.assertEqual([it["id"] for it in c2_media], [mid])

        # GET /api/chat/{cid} exposes linked media inline
        from ctx import db as db_mod
        con = db_mod.connect(self.db_path)
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated) VALUES (?, ?, ?, ?, ?)",
            ("gemini-img-test", "gemini", "Image Test Chat", "2026-12-20T00:00:00Z", "2026-12-20T00:00:00Z"),
        )
        con.commit()
        con.close()
        chat_resp = self.client.get("/api/chat/gemini-img-test").json()
        self.assertEqual([it["id"] for it in chat_resp.get("media", [])], [mid])

        # Serve original file verbatim
        r_file = self.client.get(f"/api/media/{mid}/file")
        self.assertEqual(r_file.status_code, 200)
        self.assertEqual(r_file.headers.get("content-type"), "image/png")
        self.assertEqual(r_file.content, TINY_PNG)

        # Storage stats reflect image count & size
        st = self.client.get("/api/storage/stats").json()
        self.assertTrue(st["ok"])
        self.assertEqual(st["buckets"]["media_images"]["files"], 1)
        self.assertGreater(st["buckets"]["media_images"]["bytes"], 0)
        self.assertGreater(st["total_bytes"], 0)

        # Prune clears disk & DB
        pr = self.client.post("/api/media/prune").json()
        self.assertEqual(pr["removed_files"], 1)
        st2 = self.client.get("/api/storage/stats").json()
        self.assertEqual(st2["buckets"]["media_images"]["files"], 0)

    def test_storage_toggles_and_in_app_converter(self):
        from ctx.media_store import has_pillow

        # Disable user images, keep AI images enabled
        r_set = self.client.post("/api/storage/settings", json={
            "store_user_images": False,
            "store_ai_images": True,
            "image_format_mode": "original",
        })
        self.assertEqual(r_set.status_code, 200)
        self.assertFalse(r_set.json()["settings"]["store_user_images"])

        b64 = base64.b64encode(TINY_PNG).decode("ascii")
        # User image should be skipped cleanly
        r_skip = self.client.post("/api/media/upload", json={"role": "user", "data_b64": b64}).json()
        self.assertTrue(r_skip.get("skipped"))

        # AI image is saved in original PNG
        r_ai = self.client.post("/api/media/upload", json={"role": "assistant", "data_b64": b64}).json()
        self.assertTrue(r_ai["ok"])
        mid = r_ai["id"]

        if has_pillow():
            # On-the-fly download conversion to WebP and JPG
            r_webp = self.client.get(f"/api/media/{mid}/file?fmt=webp&download=1")
            self.assertEqual(r_webp.status_code, 200)
            self.assertEqual(r_webp.headers.get("content-type"), "image/webp")
            self.assertTrue(r_webp.content.startswith(b"RIFF"))

            r_jpg = self.client.get(f"/api/media/{mid}/file?fmt=jpg")
            self.assertEqual(r_jpg.status_code, 200)
            self.assertEqual(r_jpg.headers.get("content-type"), "image/jpeg")
            self.assertTrue(r_jpg.content.startswith(b"\xff\xd8\xff"))

            # Batch in-place conversion to WebP
            conv = self.client.post("/api/media/convert", json={
                "media_id": "all",
                "target_format": "webp",
                "quality": 85,
            }).json()
            self.assertTrue(conv["ok"])
            self.assertEqual(conv["converted"], 1)


if __name__ == "__main__":
    unittest.main()

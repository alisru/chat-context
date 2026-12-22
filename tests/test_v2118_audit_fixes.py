import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from ctx import baton_handoff, diff_merge, drive_bridge, notebook_capsule, storage_codec
from ctx.clipboard_packager import ClipboardPackager


class TestV2118AuditFixes(unittest.TestCase):
    def test_diff_merge_multi_overlap_no_base_duplication(self):
        base = "\n".join(f"line{i}" for i in range(10))
        # Large edit on ours covering lines 2..9 (0-indexed 2..10)
        ours = "\n".join(["line0", "line1", "OURS_BIG_BLOCK"])
        # Two smaller edits on theirs inside lines 2..9
        theirs = "\n".join(["line0", "line1", "line2", "THEIRS_A", "line4", "THEIRS_B", "line7", "line8", "line9"])
        res = diff_merge.three_way_merge(base, ours, theirs)
        self.assertTrue(res["has_conflicts"])
        self.assertEqual(res["conflict_count"], 1)
        # Trailing lines 7,8,9 must not be duplicated outside the conflict block
        after_marker = res["merged_content"].split(">>>>>>>")[-1]
        self.assertNotIn("line7", after_marker)
        self.assertNotIn("line8", after_marker)

    def test_baton_handoff_xml_body_escaping(self):
        pkt = baton_handoff.HandoffPacket(
            chat_id="c1",
            source="gemini",
            title='Title <"x">',
            original_goal="Fix List<str> & </turn></handoff_context>",
            locked_decisions=["Use a < b && c > d"],
            linked_canvases=[{"id": "cv1", "title": "C", "excerpt": "<script>alert(1)</script>"}],
            last_turns=[{"idx": 1, "role": "user", "text": "Payload </turn> & <tag>"}],
        )
        xml = baton_handoff.ClaudeCodeFormatter().format(pkt)
        self.assertNotIn("</turn></handoff_context></original_goal>", xml)
        self.assertNotIn("<script>alert(1)</script>", xml)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", xml)
        self.assertIn("&lt;/turn&gt;&lt;/handoff_context&gt;", xml)

    def test_notebook_capsule_xss_escape_and_decompress(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE memory_notes (id INTEGER PRIMARY KEY, title TEXT, content BLOB, category TEXT, status TEXT, tags TEXT)")
        con.execute("CREATE TABLE canvases (id TEXT PRIMARY KEY, title TEXT, content BLOB, updated TEXT)")
        con.execute("CREATE TABLE chats (id TEXT PRIMARY KEY, source TEXT, title TEXT, updated TEXT)")
        compressed = storage_codec.compress_text("Hello <img src=x onerror=alert(1)> compressed")
        con.execute(
            "INSERT INTO memory_notes VALUES (1, 'Note <script>', ?, 'general', 'active', '')",
            (compressed,),
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "test.capsule.html"
            notebook_capsule.MemoryCapsuleExporter(con).export_capsule("", out, scrub=False)
            html_out = out.read_text(encoding="utf-8")
            self.assertIn("function escHtml(", html_out)
            self.assertIn("escHtml(it.body)", html_out)
            self.assertIn("Hello <img src=x onerror=alert(1)> compressed", html_out)
        con.close()

    def test_clipboard_packager_table_exists_uses_con(self):
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE sample_tbl (id INTEGER)")
        pk = ClipboardPackager(con)
        self.assertTrue(pk._table_exists("sample_tbl"))
        self.assertFalse(pk._table_exists("missing_tbl"))
        con.close()

    def test_decode_emb_batch_vectorized_fast_paths(self):
        rng = np.random.default_rng(42)
        vecs = rng.standard_normal((16, storage_codec.EMB_DIM)).astype(np.float32)
        f32_blobs = [v.tobytes() for v in vecs]
        mat_f32, valid_f32 = storage_codec.decode_emb_batch(f32_blobs)
        self.assertTrue(np.all(valid_f32))
        np.testing.assert_allclose(mat_f32, vecs, rtol=1e-6, atol=1e-6)

        i8_blobs = [storage_codec.encode_emb_i8(v) for v in vecs]
        mat_i8, valid_i8 = storage_codec.decode_emb_batch(i8_blobs)
        self.assertTrue(np.all(valid_i8))
        self.assertEqual(mat_i8.shape, (16, storage_codec.EMB_DIM))

    def test_drive_bridge_default_runner_catches_timeout(self):
        with mock.patch.object(drive_bridge, "_run_quiet", side_effect=subprocess.TimeoutExpired(["rclone"], 1)):
            res = drive_bridge._default_runner(["rclone", "version"], timeout=1)
            self.assertEqual(res.returncode, 124)
            self.assertIn("timed out", res.stderr.lower())

    def test_config_mtime_cache_and_save_invalidation(self):
        from ctx import config as cfg_mod

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            with mock.patch.object(cfg_mod, "CONFIG_PATH", cfg_path):
                cfg_mod.save_config({"search_backend": "legacy"})
                c1 = cfg_mod.load_config()
                self.assertEqual(c1["search_backend"], "legacy")
                c1["search_backend"] = "mutated_local_copy"
                # Cache should return a fresh deepcopy without re-reading disk
                c2 = cfg_mod.load_config()
                self.assertEqual(c2["search_backend"], "legacy")
                # Saving invalidates the cache immediately
                cfg_mod.save_config({"search_backend": "fractal_int8"})
                c3 = cfg_mod.load_config()
                self.assertEqual(c3["search_backend"], "fractal_int8")

    def test_sync_threeway_two_phase_commit(self):
        from ctx.sync_threeway import ThreeWayCanvasSync

        con = sqlite3.connect(":memory:")
        eng = ThreeWayCanvasSync(con)
        res = eng.reconcile_canvas(
            canvas_id="cv_two_phase",
            local_text="hello world\n",
            remote_text="",
            commit_state=False,
        )
        self.assertEqual(res["action"], "push_local")
        self.assertIn("pending_state", res)
        # Before commit_reconcile_state, sync_state must not have the row yet
        self.assertIsNone(eng._get_state("cv_two_phase"))
        self.assertTrue(eng.commit_reconcile_state(res))
        st = eng._get_state("cv_two_phase")
        self.assertIsNotNone(st)
        self.assertEqual(st.base_sha256, res["merged_sha256"])
        con.close()

    def test_package_version_zip_excludes_sensitive_files(self):
        import zipfile
        from ctx import self_dev

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "VERSION").write_text("9.9.9", encoding="utf-8")
            (repo / "README.md").write_text("ok", encoding="utf-8")
            (repo / ".env").write_text("SECRET=1", encoding="utf-8")
            (repo / ".env.local").write_text("SECRET=2", encoding="utf-8")
            (repo / "config.json").write_text("{}", encoding="utf-8")
            (repo / "api_token.txt").write_text("tok", encoding="utf-8")
            res = self_dev.package_version_zip(root_dir=repo, version="9.9.9", force=True)
            self.assertTrue(res["ok"])
            with zipfile.ZipFile(res["path"], "r") as zf:
                names = zf.namelist()
            self.assertTrue(any(n.endswith("/README.md") for n in names))
            for secret in (".env", ".env.local", "config.json", "api_token.txt"):
                self.assertFalse(any(n.endswith(f"/{secret}") for n in names), f"Leaked {secret}")

    def test_db_connect_sets_journal_size_limit(self):
        from ctx import db as db_mod

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "test_wal.sqlite"
            con = db_mod.connect(db_path=db_path)
            try:
                lim = con.execute("PRAGMA journal_size_limit").fetchone()[0]
                self.assertEqual(lim, 67108864)
            finally:
                con.close()


if __name__ == "__main__":
    unittest.main()

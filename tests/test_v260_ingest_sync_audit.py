"""Audit & regression tests for ctx/ingest.py, ctx/importers.py, ctx/sync_threeway.py, ctx/oplog_sync.py."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
import zipfile

from ctx import db, importers, ingest
from ctx.oplog_sync import DeltaOplogManager, HLCClock, InboxIngestor, JsonChatParser
from ctx.sync_threeway import ThreeWayCanvasSync, merge3, sha256_text


def _make_temp_db(tmpdir: str) -> sqlite3.Connection:
    db_path = Path(tmpdir) / "test_chats.sqlite"
    db.init_db(db_path=db_path)
    return db.connect(db_path=db_path)


class TestIngestAudit(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.con = _make_temp_db(self._td.name)
        self.canvases_dir = self.tmp / "canvases"
        self.canvases_dir.mkdir(parents=True, exist_ok=True)
        self._patch_canvases = mock.patch.object(ingest, "CANVASES_DIR", self.canvases_dir)
        self._patch_sync = mock.patch.object(ingest, "cloud_sync")
        self._patch_canvases.start()
        self._patch_sync.start()

    def tearDown(self):
        self._patch_sync.stop()
        self._patch_canvases.stop()
        self.con.close()
        self._td.cleanup()

    def test_url_canonicalization_edge_cases(self):
        # Uppercase scheme/host, /u/2/, query, fragment, trailing slash, whitespace
        cid, url, convo = ingest.canonicalize_chat_ref(
            "", "  HTTPS://GEMINI.GOOGLE.COM/u/2/app/AbC123_xyz/?hl=en#top  "
        )
        self.assertEqual(cid, "gemini-AbC123_xyz")
        self.assertEqual(url, "https://gemini.google.com/app/AbC123_xyz")
        self.assertEqual(convo, "AbC123_xyz")

        # NotebookLM with /u/0/ and notebook.google.com alias
        cid_nb, url_nb, convo_nb = ingest.canonicalize_chat_ref(
            "", "https://notebook.google.com/u/1/notebook/nb_98765432/?authuser=1"
        )
        self.assertEqual(cid_nb, "notebooklm-nb_98765432")
        self.assertEqual(url_nb, "https://notebooklm.google.com/notebook/nb_98765432")
        self.assertEqual(convo_nb, "nb_98765432")

        # ChatGPT via chat.openai.com
        cid_gpt, url_gpt, convo_gpt = ingest.canonicalize_chat_ref(
            "", "http://CHAT.OPENAI.COM/c/gpt_abc12345#bottom"
        )
        self.assertEqual(cid_gpt, "chatgpt-gpt_abc12345")
        self.assertEqual(url_gpt, "https://chatgpt.com/c/gpt_abc12345")
        self.assertEqual(convo_gpt, "gpt_abc12345")

        # Non-matching host that mentions gemini.google.com in path must not spoof Gemini ID
        cid_other, url_other, convo_other = ingest.canonicalize_chat_ref(
            "", "https://example.com/proxy/gemini.google.com/app/spoofed123"
        )
        self.assertEqual(cid_other, "")
        self.assertEqual(convo_other, "")
        self.assertTrue(url_other.startswith("https://example.com/"))

    def test_alias_migration_and_censor_no_prefix_collision(self):
        # Seed a longer chat whose convo_id shares prefix "abc12345"
        ok1, cid_long = ingest.ingest_payload(
            self.con,
            {
                "source": "gemini",
                "title": "Longer ID Chat",
                "url": "https://gemini.google.com/app/abc123456789",
                "messages": [{"role": "user", "text": "Longer chat message"}],
            },
        )
        self.assertTrue(ok1)
        self.assertEqual(cid_long, "gemini-abc123456789")

        # Ingest shorter prefix chat; must NOT absorb or delete gemini-abc123456789
        ok2, cid_short = ingest.ingest_payload(
            self.con,
            {
                "source": "gemini",
                "title": "Shorter ID Chat",
                "url": "https://gemini.google.com/app/abc12345",
                "messages": [{"role": "user", "text": "Shorter chat message"}],
            },
        )
        self.assertTrue(ok2)
        self.assertEqual(cid_short, "gemini-abc12345")

        still_exists = self.con.execute(
            "SELECT id, n_msgs FROM chats WHERE id=?", ("gemini-abc123456789",)
        ).fetchone()
        self.assertIsNotNone(still_exists)
        self.assertEqual(still_exists["n_msgs"], 1)

        # Censoring the shorter chat must NOT censor the longer prefix-sharing chat
        self.con.execute(
            "INSERT INTO censored_chats(chat_id, url, created_at) VALUES(?,?,?)",
            ("gemini-abc12345", "https://gemini.google.com/app/abc12345", "2026-01-01T00:00:00Z"),
        )
        self.con.commit()
        self.assertTrue(ingest.is_chat_censored(self.con, url="https://gemini.google.com/u/1/app/abc12345"))
        self.assertFalse(ingest.is_chat_censored(self.con, url="https://gemini.google.com/app/abc123456789"))

    def test_empty_whitespace_messages_and_null_role(self):
        # merge_messages with empty existing must still filter empty/whitespace incoming
        merged = ingest.merge_messages(
            [],
            [("user", None, ""), ("assistant", None, "   \n\t  "), ("user", None, "Real text")],
        )
        self.assertEqual(merged, [("user", None, "Real text")])

        # ingest_payload with only whitespace messages returns False
        ok_empty, reason = ingest.ingest_payload(
            self.con,
            {
                "source": "gemini",
                "url": "https://gemini.google.com/app/emptymsg01",
                "messages": [{"role": "user", "text": "   "}, {"role": "assistant", "text": "\n"}],
            },
        )
        self.assertFalse(ok_empty)
        self.assertIn("no valid", reason)

        # ingest_payload with role=None must not fail NOT NULL constraint
        ok_null_role, cid = ingest.ingest_payload(
            self.con,
            {
                "source": "gemini",
                "url": "https://gemini.google.com/app/nullrole01",
                "messages": [{"role": None, "text": "Valid content with null role"}],
            },
        )
        self.assertTrue(ok_null_role)
        row = self.con.execute("SELECT role, text FROM messages WHERE chat_id=?", (cid,)).fetchone()
        self.assertEqual(row["role"], "user")
        self.assertEqual(row["text"], "Valid content with null role")

    def test_duplicate_chat_and_canvas_upserts_and_filename_collision(self):
        payload = {
            "source": "gemini",
            "title": "Canvas Collision Test",
            "url": "https://gemini.google.com/app/canvasdup01",
            "messages": [{"role": "user", "text": "Generate two specs please"}],
            "canvases": [
                {"title": "API: v1", "type": "markdown", "content": "Specification alpha " * 10},
                {"title": "API / v1", "type": "markdown", "content": "Specification beta " * 10},
            ],
        }
        changed1 = {}
        ok1, cid = ingest.ingest_payload(self.con, payload, changed_out=changed1)
        self.assertTrue(ok1)
        self.assertTrue(changed1["changed"])

        rows = self.con.execute(
            "SELECT id, title, file_path FROM canvases WHERE chat_id=? ORDER BY title", (cid,)
        ).fetchall()
        self.assertEqual(len(rows), 2)
        # Distinct on-disk file paths despite identical sanitized base filename
        self.assertNotEqual(rows[0]["file_path"], rows[1]["file_path"])
        self.assertTrue(Path(rows[0]["file_path"]).exists())
        self.assertTrue(Path(rows[1]["file_path"]).exists())

        # Re-ingesting identical payload must be a no-op
        changed2 = {}
        ok2, _ = ingest.ingest_payload(self.con, payload, changed_out=changed2)
        self.assertTrue(ok2)
        self.assertFalse(changed2["changed"])

    def test_very_large_canvas_and_fts5_sync(self):
        large_body = "# Massive Technical Blueprint\n\n" + ("quantum_needle_token_99 " * 5) + ("lorem ipsum dolor sit amet " * 40000)
        self.assertGreater(len(large_body), 1_000_000)

        title = ingest.resolve_canvas_title("Untitled Canvas", large_body)
        self.assertEqual(title, "Massive Technical Blueprint")

        ok, cid = ingest.ingest_payload(
            self.con,
            {
                "source": "gemini",
                "title": "Large Canvas Chat",
                "url": "https://gemini.google.com/app/largecv01",
                "messages": [{"role": "user", "text": "Initial message alpha"}],
                "canvases": [{"title": "Untitled", "type": "markdown", "content": large_body}],
            },
        )
        self.assertTrue(ok)

        # Verify canvases_fts indexed the large canvas
        hits = self.con.execute(
            "SELECT chat_id FROM canvases_fts WHERE canvases_fts MATCH 'quantum_needle_token_99'"
        ).fetchall()
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["chat_id"], cid)

        # Seed a stale chunk + chunks_fts entry, then update messages via ingest_payload
        cur = self.con.execute(
            "INSERT INTO chunks(chat_id, idx, text) VALUES(?, 0, ?)",
            (cid, "stale_obsolete_chunk_token_77"),
        )
        self.con.execute(
            "INSERT INTO chunks_fts(rowid, text, chat_id) VALUES(?, ?, ?)",
            (cur.lastrowid, "stale_obsolete_chunk_token_77", cid),
        )
        self.con.commit()

        ok2, _ = ingest.ingest_payload(
            self.con,
            {
                "source": "gemini",
                "title": "Large Canvas Chat",
                "url": "https://gemini.google.com/app/largecv01",
                "messages": [
                    {"role": "user", "text": "Initial message alpha"},
                    {"role": "assistant", "text": "Follow-up response beta"},
                ],
            },
        )
        self.assertTrue(ok2)
        stale_chunks = self.con.execute("SELECT count(*) FROM chunks WHERE chat_id=?", (cid,)).fetchone()[0]
        stale_fts = self.con.execute(
            "SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'stale_obsolete_chunk_token_77'"
        ).fetchone()[0]
        self.assertEqual(stale_chunks, 0)
        self.assertEqual(stale_fts, 0)

    def test_transaction_safety_savepoint_and_antigravity_null_mtime(self):
        # Outer transaction must remain uncommitted after ingest_payload succeeds
        self.con.execute("BEGIN")
        self.con.execute(
            "INSERT INTO chats(id, source, title) VALUES('outer-sentinel', 'test', 'Outer')"
        )
        ok, cid = ingest.ingest_payload(
            self.con,
            {
                "source": "claude",
                "url": "https://claude.ai/chat/txsafe-001",
                "messages": [{"role": "user", "text": "Inside outer transaction"}],
            },
        )
        self.assertTrue(ok)
        self.assertTrue(self.con.in_transaction)
        # Rolling back the outer transaction rolls back both outer-sentinel and cid
        self.con.rollback()
        self.assertIsNone(self.con.execute("SELECT id FROM chats WHERE id=?", (cid,)).fetchone())

        # ingest_antigravity with NULL src_mtime in DB must not raise TypeError
        brain_dir = self.tmp / "brain"
        logs_dir = brain_dir / "session_null_mtime" / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        (logs_dir / "transcript.jsonl").write_text(
            json.dumps({"type": "USER_INPUT", "created_at": "2026-01-01T00:00:00Z", "content": "Hello brain"}) + "\n",
            encoding="utf-8",
        )
        self.con.execute(
            "INSERT INTO chats(id, source, title, src_mtime, n_msgs) VALUES('session_null_mtime', 'antigravity', 'Old', NULL, 0)"
        )
        self.con.commit()
        n_new, n_skip, n_fail = ingest.ingest_antigravity(self.con, brain=brain_dir)
        self.assertEqual(n_fail, 0)
        self.assertEqual(n_new, 1)


class TestImportersAudit(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.con = _make_temp_db(self._td.name)
        self._patch_sync = mock.patch.object(ingest, "cloud_sync")
        self._patch_sync.start()

    def tearDown(self):
        self._patch_sync.stop()
        self.con.close()
        self._td.cleanup()

    def test_malformed_markdown_chatgpt_and_non_utf8_files(self):
        # Gemini markdown with empty prompt section & thinking-only response
        md_file = self.tmp / "custom_export.md"
        md_file.write_text(
            "# My Export\n\n## Prompt:\n   \n## Response:\n> Thinking: hidden\n\nReal answer here\n",
            encoding="utf-8",
        )
        parsed = importers.parse_chat_file(md_file)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["source"], "gemini")
        self.assertEqual(parsed["messages"], [("assistant", None, "Real answer here")])

        # ChatGPT copy-paste with empty turn and non-UTF8 bytes
        gpt_file = self.tmp / "chatgpt_bad_bytes.txt"
        gpt_file.write_bytes(b"You said:\n   \nChatGPT said: Hello \xff\xfe world\n")
        parsed_gpt = importers.parse_chat_file(gpt_file)
        self.assertIsNotNone(parsed_gpt)
        self.assertEqual(len(parsed_gpt["messages"]), 1)
        self.assertEqual(parsed_gpt["messages"][0][0], "assistant")
        self.assertIn("Hello", parsed_gpt["messages"][0][2])

    def test_malformed_json_chat_and_empty_conversations(self):
        # Invalid JSON
        self.assertEqual(importers.parse_json_chat("{not valid json", "bad.json"), (None, "", []))
        # Non-list messages
        t, u, m = importers.parse_json_chat(json.dumps({"title": 123, "url": ["bad"], "messages": 42}), "bad2.json")
        self.assertEqual(t, "bad2")
        self.assertEqual(u, "")
        self.assertEqual(m, [])
        # Empty conversation & non-dict elements
        _, _, m2 = importers.parse_json_chat(json.dumps({"messages": [None, "str", {"role": "user", "text": "  "}]}), "empty.json")
        self.assertEqual(m2, [])

    def test_malformed_takeout_json_and_html(self):
        # Non-UTF8 raw bytes + invalid JSON
        self.assertEqual(importers.parse_gemini_takeout_json(b"\xff\xfe not json"), [])
        # Non-list JSON root
        self.assertEqual(importers.parse_gemini_takeout_json('{"not": "a list"}'), [])
        # Malformed entry field types
        malformed = [
            {"title": 12345, "time": ["bad"], "safeHtmlItem": "not-a-list", "details": 99},
            {
                "title": "Prompted Hello Takeout",
                "time": "2026-01-01T10:00:00Z",
                "safeHtmlItem": [{"html": "<p>Answer</p>"}, "bad-item"],
                "details": [{"url": 999}, {"url": "https://gemini.google.com/app/takeout01"}],
            },
        ]
        payloads = importers.parse_gemini_takeout_json(malformed)
        self.assertEqual(len(payloads), 1)
        self.assertEqual(payloads[0]["url"], "https://gemini.google.com/app/takeout01")

        # Empty / None HTML
        self.assertEqual(importers.parse_gemini_takeout_html(""), [])
        self.assertEqual(importers.parse_gemini_takeout_html(None), [])  # type: ignore[arg-type]

    def test_malformed_claude_zip_and_cas_json(self):
        # Missing ZIP
        res_missing = importers.import_claude_export_zip(self.tmp / "nope.zip", con=self.con)
        self.assertFalse(res_missing.get("ok", True))

        # Corrupt ZIP
        bad_zip = self.tmp / "corrupt.zip"
        bad_zip.write_bytes(b"not a zip archive")
        res_corrupt = importers.import_claude_export_zip(bad_zip, con=self.con)
        self.assertFalse(res_corrupt.get("ok", True))

        # ZIP missing conversations.json
        no_conv_zip = self.tmp / "no_conv.zip"
        with zipfile.ZipFile(no_conv_zip, "w") as z:
            z.writestr("other.txt", "hello")
        res_no_conv = importers.import_claude_export_zip(no_conv_zip, con=self.con)
        self.assertFalse(res_no_conv.get("ok", True))

        # ZIP with malformed entries alongside a valid conversation
        mixed_zip = self.tmp / "mixed.zip"
        convs = [
            "not-a-dict",
            {"uuid": "empty-conv", "name": "Empty", "chat_messages": []},
            {
                "uuid": "valid-conv-1",
                "name": 42,
                "chat_messages": [
                    "bad-msg",
                    {
                        "sender": "human",
                        "text": "Hi Claude",
                        "content": "not-a-list",
                    },
                    {
                        "sender": "assistant",
                        "content": [
                            {"type": "text", "text": "Hello human!"},
                            {"type": "tool_use", "name": "artifacts", "input": {"title": 123, "content": None}},
                        ],
                    },
                ],
            },
        ]
        with zipfile.ZipFile(mixed_zip, "w") as z:
            z.writestr("conversations.json", json.dumps(convs))
        res_mixed = importers.import_claude_export_zip(mixed_zip, con=self.con)
        self.assertEqual(res_mixed["imported"], 1)
        self.assertEqual(res_mixed["failed"], 0)

        # Malformed CAS JSON (non-dict root)
        bad_cas = self.tmp / "bad_cas.json"
        bad_cas.write_text("[1, 2, 3]", encoding="utf-8")
        res_cas = importers.import_cas_export_json(bad_cas, con=self.con)
        self.assertFalse(res_cas.get("ok", True))

    def test_import_canvases_folder_plain_sqlite_and_compressed_content(self):
        from ctx.storage_codec import compress_text

        db_path = self.tmp / "plain_canvases.sqlite"
        db.init_db(db_path=db_path)
        plain_con = sqlite3.connect(str(db_path))  # standard tuple rows, no Row factory
        try:
            cv_dir = self.tmp / "canvases_in"
            cv_dir.mkdir()
            body = "# Architecture Spec\n" + ("Detailed SQLite WAL specification text. " * 6)
            md_file = cv_dir / "spec.md"
            md_file.write_text(body, encoding="utf-8")
            (cv_dir / "spec.md.meta.json").write_text(
                json.dumps({"title": 123, "type": ["bad"], "chat_id": None}),
                encoding="utf-8",
            )

            res1 = importers.import_canvases_folder(plain_con, cv_dir, workspace="default")
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["imported"], 1)
            self.assertEqual(res1["failed"], 0)

            # Compress stored content in DB, then re-import -> should skip without crashing
            row = plain_con.execute("SELECT id, content FROM canvases").fetchone()
            plain_con.execute("UPDATE canvases SET content=? WHERE id=?", (compress_text(row[1]), row[0]))
            plain_con.commit()

            res2 = importers.import_canvases_folder(plain_con, cv_dir, workspace="default")
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["skipped"], 1)
            self.assertEqual(res2["imported"], 0)
        finally:
            plain_con.close()

    def test_json_content_blocks_and_takeout_mixed_timezones(self):
        payload = {
            "title": "Block Chat",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "Hello"}, {"type": "text", "text": "blocks"}]},
                {"role": "assistant", "content": {"parts": ["Reply part"]}},
            ],
        }
        title, _, msgs = importers.parse_json_chat(json.dumps(payload), "blocks.json")
        self.assertEqual(title, "Block Chat")
        self.assertEqual(msgs[0][2], "Hello\nblocks")
        self.assertEqual(msgs[1][2], "Reply part")

        takeout_mixed = [
            {
                "title": "Prompted Second in UTC",
                "time": "2026-01-01T05:00:00+00:00",
                "safeHtmlItem": [{"html": "<p>Answer 2</p>"}],
                "details": [{"url": "https://gemini.google.com/app/tztest01"}],
            },
            {
                "title": "Prompted First in UTC",
                "time": "2026-01-01T10:00:00+10:00",  # 00:00:00Z (earlier!)
                "safeHtmlItem": [{"html": "<p>Answer 1</p>"}],
                "details": [{"url": "https://gemini.google.com/app/tztest01"}],
            },
        ]
        parsed = importers.parse_gemini_takeout_json(takeout_mixed)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["messages"][0]["text"], "First in UTC")


class TestSyncThreeWayAudit(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.con = _make_temp_db(self._td.name)
        self.syncer = ThreeWayCanvasSync(self.con)

    def tearDown(self):
        self.con.close()
        self._td.cleanup()

    def test_merge3_identical_changes_and_delete_vs_modify(self):
        # Identical hunk change + disjoint changes -> clean merge
        base = "a\nx\nb\nc\nd\n"
        local = "a_same\nx\nb_local\nc\nd\n"
        remote = "a_same\nx\nb\nc\nd_remote\n"
        res = merge3(base, local, remote)
        self.assertFalse(res["has_conflicts"])
        self.assertEqual(res["merged_text"], "a_same\nx\nb_local\nc\nd_remote\n")

        # Delete vs modify on same line -> conflict
        res_del = merge3("a\nb\nc\n", "a\nc\n", "a\nb_modified\nc\n")
        self.assertTrue(res_del["has_conflicts"])
        self.assertEqual(res_del["conflict_count"], 1)
        self.assertIn("<<<<<<< LOCAL", res_del["merged_text"])
        self.assertIn("b_modified", res_del["merged_text"])

        # Whole-file delete vs modify -> conflict
        res_wdel = merge3("line1\nline2\n", "", "line1\nline2_mod\n")
        self.assertTrue(res_wdel["has_conflicts"])
        self.assertEqual(res_wdel["conflict_count"], 1)

    def test_reconcile_missing_base_hash_and_corrupt_base_text(self):
        # First sync with no base: local present, remote empty -> push_local
        r1 = self.syncer.reconcile_canvas("cv-first", "hello\n", "")
        self.assertEqual(r1["action"], "push_local")

        # Simulate legacy/corrupt row: base_sha256 is set, but base_text is empty ""
        orig_sha = sha256_text("original content\n")
        self.con.execute(
            """INSERT INTO sync_state(canvas_id, file_path, base_sha256, local_sha256, remote_sha256, gdoc_rev_id, base_text, updated_at)
               VALUES(?, ?, ?, ?, ?, '', '', '2026-01-01T00:00:00Z')""",
            ("cv-corrupt-base", "", orig_sha, orig_sha, orig_sha),
        )
        self.con.commit()

        # Local deleted file (""), remote modified file -> MUST conflict, not silently accept remote
        r_del_mod = self.syncer.reconcile_canvas("cv-corrupt-base", "", "remote modified\n")
        self.assertEqual(r_del_mod["action"], "conflict")
        self.assertTrue(r_del_mod["has_conflicts"])
        self.assertEqual(r_del_mod["base_sha256"], orig_sha)

    def test_unicode_surrogate_and_path_safety_scan(self):
        # Unicode + lone surrogate must not crash sha256_text or merge3
        s_uni = "日本語 🚀 café\r\n"
        self.assertEqual(len(sha256_text(s_uni)), 64)
        self.assertEqual(len(sha256_text("bad\ud800surrogate")), 64)
        m_uni = merge3("α\nβ\nγ\n", "α🚀\nβ\nγ\n", "α\nβ\nγ日本語\n")
        self.assertFalse(m_uni["has_conflicts"])
        self.assertEqual(m_uni["merged_text"], "α🚀\nβ\nγ日本語\n")

        # Path safety: symlink escaping folder must be skipped & not inflate scanned_count
        outside = self.tmp / "outside_secret.md"
        outside.write_text("secret outside content", encoding="utf-8")
        scan_dir = self.tmp / "scan_root"
        scan_dir.mkdir()
        (scan_dir / "valid.md").write_text("# Valid\nHello\n", encoding="utf-8")
        (scan_dir / "binary.txt").write_bytes(b"\x00\xff\xfe\x80binary_payload")
        os.symlink(outside, scan_dir / "escape.md")

        scan = self.syncer.scan_local_folder(scan_dir)
        self.assertEqual(scan["scanned_count"], 2)
        paths = [r["relative_path"] for r in scan["new_local_files"]]
        self.assertIn("valid.md", paths)
        self.assertIn("binary.txt", paths)
        self.assertNotIn("escape.md", paths)


class TestOplogSyncAudit(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.con = _make_temp_db(self._td.name)

    def tearDown(self):
        self.con.close()
        self._td.cleanup()

    def test_hlc_parse_skew_ordering_and_restart_monotonicity(self):
        # Reject unicode digits in HLC
        with self.assertRaises(ValueError):
            HLCClock.parse("1700000000000-000²-devA")

        # Future-skewed remote HLC advances local clock & persists across restart
        oplog_dir = self.tmp / "oplog_skew"
        oplog_dir.mkdir()
        future_ms = 4_000_000_000_000  # Year 2096
        future_hlc = f"{future_ms:013d}-0005-remoteDev"
        ev = {
            "hlc": future_hlc,
            "device_id": "remoteDev",
            "op": "upsert",
            "table": "memory_notes",
            "record": {"title": "SkewNote", "content": "from future"},
        }
        (oplog_dir / "remoteDev.jsonl").write_text(json.dumps(ev) + "\n", encoding="utf-8")

        mgr1 = DeltaOplogManager(self.con, oplog_dir, device_id="localDev")
        rep1 = mgr1.replay_remote_oplogs()
        self.assertEqual(rep1["inserted"], 1)
        self.assertEqual(rep1["last_hlc"], future_hlc)

        # Simulate process restart: new manager must seed clock from persisted last_hlc
        mgr2 = DeltaOplogManager(self.con, oplog_dir, device_id="localDev")
        local_ev = mgr2.append_event("upsert", "memory_notes", {"title": "SkewNote", "content": "local override"})
        self.assertGreater(HLCClock.compare(local_ev["hlc"], future_hlc), 0)

        rep2 = mgr2.replay_remote_oplogs()
        self.assertEqual(rep2["updated"], 1)
        row = self.con.execute("SELECT content FROM memory_notes WHERE title='SkewNote'").fetchone()
        self.assertEqual(row["content"], "local override")

    def test_corrupt_jsonl_corrupt_state_entity_key_and_idempotent_replay(self):
        oplog_dir = self.tmp / "oplog_corrupt"
        oplog_dir.mkdir()

        # Corrupt .applied_state.json with wrong value types
        (oplog_dir / DeltaOplogManager.STATE_FILENAME).write_text(
            json.dumps({"applied_hashes": None, "applied_hlcs": "bad", "note_hlcs": [1, 2], "last_hlc": "not-an-hlc"}),
            encoding="utf-8",
        )

        # Mix corrupt JSONL lines with valid out-of-order events and conflicting active entity_key
        lines = [
            "{truncated json line",
            "[1, 2, 3]",
            "null",
            json.dumps({"hlc": "bad-hlc", "op": "upsert", "table": "memory_notes", "record": {"title": "X"}}),
            # Valid HLC but non-dict record must not crash transaction
            json.dumps({"hlc": "1700000000001-0000-devA", "device_id": "devA", "op": "upsert", "table": "memory_notes", "record": "corrupt_record"}),
            # Newer event written earlier in file
            json.dumps({"hlc": "1700000000010-0000-devB", "device_id": "devB", "op": "upsert", "table": "memory_notes", "record": {"title": "OrderNote", "content": "newer", "entity_key": "shared_ek"}}),
            # Older event written later in file (must apply first, then newer wins)
            json.dumps({"hlc": "1700000000005-0000-devA", "device_id": "devA", "op": "upsert", "table": "memory_notes", "record": {"title": "OrderNote", "content": "older"}}),
            # Different title claiming same active entity_key -> must supersede cleanly without IntegrityError
            json.dumps({"hlc": "1700000000020-0000-devC", "device_id": "devC", "op": "upsert", "table": "memory_notes", "record": {"title": "SecondTitle", "content": "takes over", "entity_key": "shared_ek"}}),
        ]
        (oplog_dir / "mixed.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

        mgr = DeltaOplogManager(self.con, oplog_dir, device_id="devLocal")
        rep1 = mgr.replay_remote_oplogs()
        self.assertEqual(rep1["applied"], 3)
        r_order = self.con.execute("SELECT content, status FROM memory_notes WHERE title='OrderNote'").fetchone()
        self.assertEqual(r_order["content"], "newer")
        self.assertEqual(r_order["status"], "superseded")
        r_second = self.con.execute("SELECT content, status FROM memory_notes WHERE title='SecondTitle'").fetchone()
        self.assertEqual(r_second["content"], "takes over")
        self.assertEqual(r_second["status"], "active")

        # Idempotent second replay
        rep2 = mgr.replay_remote_oplogs()
        self.assertEqual(rep2["applied"], 0)
        self.assertGreaterEqual(rep2["skipped_duplicate"], 4)

    def test_inbox_empty_malformed_symlink_and_stale_chunks(self):
        inbox_dir = self.tmp / "inbox"
        inbox_dir.mkdir()
        ing = InboxIngestor(self.con, inbox_dir)

        # Empty inbox
        res_empty = ing.scan_and_ingest(move_processed=False)
        self.assertEqual(res_empty["ingested_count"], 0)
        self.assertEqual(res_empty["errors"], [])

        # Empty/whitespace files & symlink escaping inbox must be skipped
        (inbox_dir / "blank.md").write_text("   \n\t  ", encoding="utf-8")
        outside = self.tmp / "outside.md"
        outside.write_text("# Outside\nShould not ingest", encoding="utf-8")
        os.symlink(outside, inbox_dir / "escape.md")

        # Malformed JSON with messages=null must not raise TypeError
        (inbox_dir / "null_msgs.json").write_text('{"title": "NullMsgs", "messages": null}', encoding="utf-8")
        res = ing.scan_and_ingest(move_processed=False)
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["ingested_count"], 1)
        self.assertEqual(len(res["ingested_canvas_ids"]), 0)

        # Verify stale chunks are cleaned on re-ingest
        chat_id = res["ingested_chat_ids"][0]
        cur = self.con.execute("INSERT INTO chunks(chat_id, idx, text) VALUES(?, 0, 'inbox_stale_tok')", (chat_id,))
        self.con.execute("INSERT INTO chunks_fts(rowid, text, chat_id) VALUES(?, 'inbox_stale_tok', ?)", (cur.lastrowid, chat_id))
        self.con.commit()

        ing.scan_and_ingest(move_processed=False)
        self.assertEqual(self.con.execute("SELECT count(*) FROM chunks WHERE chat_id=?", (chat_id,)).fetchone()[0], 0)
        self.assertEqual(
            self.con.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'inbox_stale_tok'").fetchone()[0], 0
        )


if __name__ == "__main__":
    unittest.main()

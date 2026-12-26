"""Comprehensive audit & regression tests for Chat Context v2.6.0 storage, DB, codec, migration, and index guard."""
from __future__ import annotations

import hashlib
import sqlite3
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import numpy as np

from ctx.db import (
    DecompressingRow,
    _rebuild_chunks_fts,
    connect,
    init_db,
    migrate_fts_tokenizers,
)
from ctx.embed import chunk_messages
from ctx.index_guard import IndexProvenanceGuard
from ctx.storage_codec import (
    EMB_BYTES_I8_F16,
    EMB_BYTES_I8_SYM,
    EMB_BYTES_RES_INT4,
    EMB_DIM,
    TEXT_ZLIB_MAGIC,
    compress_text,
    decode_chunk_residual_int4,
    decode_emb_batch,
    decode_emb_blob,
    decompress_text,
    encode_chunk_residual_int4,
    encode_emb_i8,
    reconstruct_chunks,
)
from ctx.storage_migrate import optimize_database


def _unit_vec(seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(EMB_DIM).astype(np.float32)
    return v / np.linalg.norm(v)


class TestDbPragmasIndexesAndFts(unittest.TestCase):
    def test_wal_pragmas_and_query_plan_indexes(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "audit.sqlite"
            init_db(dbp)
            con = connect(dbp)
            try:
                self.assertEqual(con.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertEqual(con.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertGreaterEqual(con.execute("PRAGMA busy_timeout").fetchone()[0], 30000)

                # Seed rows so SQLite query planner considers indexes
                con.execute(
                    "INSERT INTO chats(id, source, title, updated, url, topic_id) VALUES(?, ?, ?, ?, ?, ?)",
                    ("c1", "gemini", "T1", "2026-12-10T00:00:00Z", "https://example.com/1", None),
                )
                con.execute(
                    "INSERT INTO chunks(chat_id, idx, text) VALUES(?, ?, ?)",
                    ("c1", 0, "hello world"),
                )
                con.commit()

                # Verify key indexes exist
                idx_names = {
                    r[0]
                    for r in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    ).fetchall()
                }
                for expected in (
                    "idx_chats_url",
                    "idx_chats_topic",
                    "idx_chats_updated",
                    "idx_chunks_chat_idx",
                    "idx_topic_tree_leaf",
                    "idx_topic_tree_d1",
                    "idx_topic_tree_d2",
                ):
                    self.assertIn(expected, idx_names)

                # Confirm EXPLAIN QUERY PLAN uses indexes (no full table scan)
                plan_url = " ".join(
                    str(r[3])
                    for r in con.execute(
                        "EXPLAIN QUERY PLAN SELECT id FROM chats WHERE url = ?",
                        ("https://example.com/1",),
                    ).fetchall()
                )
                self.assertIn("USING INDEX idx_chats_url", plan_url)

                plan_chunk = " ".join(
                    str(r[3])
                    for r in con.execute(
                        "EXPLAIN QUERY PLAN SELECT text FROM chunks WHERE chat_id = ? ORDER BY idx ASC LIMIT 1",
                        ("c1",),
                    ).fetchall()
                )
                self.assertIn("idx_chunks_chat_idx", plan_chunk)
                self.assertNotIn("USE TEMP B-TREE", plan_chunk)
            finally:
                con.close()

    def test_decompressing_row_edge_cases(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "row.sqlite"
            init_db(dbp)
            con = connect(dbp)
            try:
                long_txt = "lossless zlib test payload " * 20
                comp = compress_text(long_txt)
                corrupt_z6 = TEXT_ZLIB_MAGIC + b"\x00corrupt-zlib-bytes"
                emb_blob = encode_emb_i8(_unit_vec(7))

                con.execute(
                    "INSERT INTO chats(id, source, title, emb) VALUES(?, ?, ?, ?)",
                    ("c1", "gemini", "RowTest", emb_blob),
                )
                con.execute(
                    "INSERT INTO messages(chat_id, idx, role, text) VALUES(?, ?, ?, ?)",
                    ("c1", 0, "user", comp),
                )
                con.execute(
                    "INSERT INTO messages(chat_id, idx, role, text) VALUES(?, ?, ?, ?)",
                    ("c1", 1, "assistant", corrupt_z6),
                )
                con.commit()

                row0 = con.execute("SELECT text FROM messages WHERE chat_id='c1' AND idx=0").fetchone()
                self.assertIsInstance(row0, DecompressingRow)
                self.assertEqual(row0["text"], long_txt)
                self.assertEqual(row0["TEXT"], long_txt)

                # Corrupt Z6 bytes fall back to raw bytes without crashing
                row1 = con.execute("SELECT text FROM messages WHERE chat_id='c1' AND idx=1").fetchone()
                self.assertEqual(row1["text"], corrupt_z6)

                # Embedding BLOBs are not altered
                crow = con.execute("SELECT emb FROM chats WHERE id='c1'").fetchone()
                self.assertEqual(crow["emb"], emb_blob)

                with self.assertRaises(IndexError):
                    _ = row0["nonexistent_col"]
            finally:
                con.close()

    def test_fts5_tokenizer_migration_preserves_span_deduped_chunks(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "legacy_fts.sqlite"
            init_db(dbp)
            con = sqlite3.connect(dbp)
            try:
                # Replace chunks_fts with a legacy tokenizer (no porter)
                con.execute("DROP TABLE chunks_fts")
                con.execute(
                    "CREATE VIRTUAL TABLE chunks_fts USING fts5(text, chat_id UNINDEXED, content='chunks', content_rowid='id')"
                )
                con.execute("INSERT INTO chats(id, source, title) VALUES('c1', 'gemini', 'Migration')")
                con.execute(
                    "INSERT INTO messages(chat_id, idx, role, text) VALUES('c1', 0, 'user', 'quantum cryptography lattice')"
                )
                # Insert a span-deduplicated chunk (text='')
                con.execute(
                    "INSERT INTO chunks(chat_id, idx, text, m_start, c_start, m_end, c_end) "
                    "VALUES('c1', 0, '', 0, 0, 0, 35)"
                )
                con.commit()

                res = migrate_fts_tokenizers(con)
                self.assertTrue(res.get("chunks_fts"))

                hits = con.execute(
                    "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'cryptography'"
                ).fetchall()
                self.assertEqual(len(hits), 1)
            finally:
                con.close()


class TestStorageCodecEdgeCases(unittest.TestCase):
    def test_text_codec_empty_none_corrupt_and_non_utf8(self):
        # Empty / None
        self.assertEqual(compress_text(""), "")
        self.assertIsNone(compress_text(None))  # type: ignore[arg-type]
        self.assertEqual(decompress_text(None), "")
        self.assertEqual(decompress_text(""), "")
        self.assertEqual(decompress_text(b""), "")

        # Corrupt zlib bytes with Z6 magic header must not crash
        corrupt = TEXT_ZLIB_MAGIC + b"not-valid-zlib-stream"
        out = decompress_text(corrupt)
        self.assertIsInstance(out, str)
        self.assertGreater(len(out), 0)

        # Valid zlib payload containing non-UTF-8 bytes must decode decompressed payload (not raw compressed bytes)
        raw_non_utf8 = b"hello \xff\xfe world"
        comp_non_utf8 = TEXT_ZLIB_MAGIC + zlib.compress(raw_non_utf8, 6)
        decoded = decompress_text(comp_non_utf8)
        self.assertIn("hello", decoded)
        self.assertIn("world", decoded)
        self.assertNotIn("Z6", decoded)

        # Plain non-UTF8 bytes without magic header
        plain_non_utf8 = decompress_text(b"abc\xffdef")
        self.assertIn("abc", plain_non_utf8)
        self.assertIn("def", plain_non_utf8)

        # Lone UTF-16 surrogate in compress_text must not raise UnicodeEncodeError
        surrogate_str = ("prefix " * 30) + "\ud800" + (" suffix" * 30)
        self.assertEqual(compress_text(surrogate_str), surrogate_str)

    def test_embedding_codec_zero_nan_inf_and_corrupt_scales(self):
        # Zero, NaN, +Inf, -Inf, subnormal
        for bad_vec in (
            np.zeros(EMB_DIM, dtype=np.float32),
            np.full(EMB_DIM, np.nan, dtype=np.float32),
            np.full(EMB_DIM, np.inf, dtype=np.float32),
            np.full(EMB_DIM, -np.inf, dtype=np.float32),
            np.array([np.nan] + [1.0] * (EMB_DIM - 1), dtype=np.float32),
            np.full(EMB_DIM, 1e-44, dtype=np.float32),
        ):
            blob = encode_emb_i8(bad_vec)
            self.assertEqual(len(blob), EMB_BYTES_I8_SYM)
            dec = decode_emb_blob(blob)
            self.assertTrue(np.all(np.isfinite(dec)))
            np.testing.assert_array_equal(dec, np.zeros(EMB_DIM, dtype=np.float32))

        # None / invalid lengths raise ValueError
        with self.assertRaises(ValueError):
            decode_emb_blob(None)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            decode_emb_blob(b"")
        with self.assertRaises(ValueError):
            encode_emb_i8(np.zeros(10, dtype=np.float32))

        # Corrupt NaN / Inf scale header in 388B and 386B blobs must decode to finite zeros
        for bad_scale in (float("nan"), float("inf"), float("-inf")):
            b388 = struct.pack("<f", bad_scale) + bytes([1] * EMB_DIM)
            dec388 = decode_emb_blob(b388)
            self.assertTrue(np.all(np.isfinite(dec388)))
            np.testing.assert_array_equal(dec388, np.zeros(EMB_DIM, dtype=np.float32))

            b386 = np.array([np.float16(bad_scale)], dtype="<f2").tobytes() + bytes([1] * EMB_DIM)
            dec386 = decode_emb_blob(b386)
            self.assertTrue(np.all(np.isfinite(dec386)))
            np.testing.assert_array_equal(dec386, np.zeros(EMB_DIM, dtype=np.float32))

            # Batch fast path (all 388B) and mixed path (388B + 386B)
            mat_fast, valid_fast = decode_emb_batch([b388, encode_emb_i8(_unit_vec(2))])
            np.testing.assert_array_equal(valid_fast, [False, True])
            self.assertTrue(np.all(np.isfinite(mat_fast)))
            np.testing.assert_array_equal(mat_fast[0], np.zeros(EMB_DIM, dtype=np.float32))

            mat_mix, valid_mix = decode_emb_batch([b388, b386, None, b""])
            np.testing.assert_array_equal(valid_mix, [False, False, False, False])
            self.assertTrue(np.all(np.isfinite(mat_mix)))

    def test_residual_int4_nan_inf_and_invalid_inputs(self):
        valid_chunk = _unit_vec(10)
        nan_chat = np.full(EMB_DIM, np.nan, dtype=np.float32)
        inf_chat = np.full(EMB_DIM, np.inf, dtype=np.float32)

        # Valid chunk with NaN/Inf chat_vec should still encode residual cleanly (alpha=0)
        for bad_chat in (nan_chat, inf_chat):
            blob = encode_chunk_residual_int4(valid_chunk, bad_chat)
            self.assertEqual(len(blob), EMB_BYTES_RES_INT4)
            dec = decode_chunk_residual_int4(blob, bad_chat)
            self.assertTrue(np.all(np.isfinite(dec)))
            self.assertGreater(float(np.linalg.norm(dec)), 0.5)

        # Corrupt NaN/Inf header in residual blob decodes to finite output
        corrupt_res = np.array([np.float16(np.nan), np.float16(np.inf)], dtype="<f2").tobytes() + bytes(EMB_DIM // 2)
        dec_corrupt = decode_chunk_residual_int4(corrupt_res, valid_chunk)
        self.assertTrue(np.all(np.isfinite(dec_corrupt)))

        with self.assertRaises(ValueError):
            decode_chunk_residual_int4(None, valid_chunk)  # type: ignore[arg-type]

    def test_reconstruct_chunks_edge_cases(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "recon.sqlite"
            init_db(dbp)
            con = sqlite3.connect(dbp)
            try:
                self.assertEqual(reconstruct_chunks(con, []), {})
                con.execute("INSERT INTO chats(id, source, title) VALUES('c1', 'gemini', 'T')")
                con.execute("INSERT INTO messages(chat_id, idx, role, text) VALUES('c1', 0, 'user', 'abc')")
                con.execute("INSERT INTO messages(chat_id, idx, role, text) VALUES('c1', 1, 'assistant', 'def')")
                # Inverted span pointers (m_start > m_end)
                cur1 = con.execute(
                    "INSERT INTO chunks(chat_id, idx, text, m_start, c_start, m_end, c_end) "
                    "VALUES('c1', 0, '', 1, 0, 0, 5)"
                )
                # Missing message index
                cur2 = con.execute(
                    "INSERT INTO chunks(chat_id, idx, text, m_start, c_start, m_end, c_end) "
                    "VALUES('c1', 1, '', 99, 0, 99, 5)"
                )
                con.commit()
                res = reconstruct_chunks(con, [cur1.lastrowid, cur2.lastrowid])
                self.assertEqual(res[cur1.lastrowid], "")
                self.assertEqual(res[cur2.lastrowid], "")
            finally:
                con.close()


class TestStorageMigrateEdgeCases(unittest.TestCase):
    def test_empty_dbs_and_missing_file(self):
        with tempfile.TemporaryDirectory() as td:
            # Missing DB raises FileNotFoundError
            with self.assertRaises(FileNotFoundError):
                optimize_database(Path(td) / "does_not_exist.sqlite")

            # 0-byte empty file
            zero_db = Path(td) / "zero.sqlite"
            zero_db.touch()
            s0 = optimize_database(zero_db, compress_messages=True, dedup_chunks=True)
            self.assertEqual(s0["embeddings_migrated"], 0)
            self.assertEqual(s0["messages_compressed"], 0)
            self.assertEqual(s0["chunks_deduped"], 0)

            # Initialized DB with 0 rows
            empty_db = Path(td) / "empty.sqlite"
            init_db(empty_db)
            s1 = optimize_database(empty_db, compress_messages=True, dedup_chunks=True)
            self.assertEqual(s1["embeddings_migrated"], 0)
            self.assertEqual(s1["embeddings_split"], 0)
            self.assertEqual(s1["messages_compressed"], 0)
            self.assertEqual(s1["chunks_deduped"], 0)
            self.assertEqual(s1["page_size_after"], 16384)

    def test_idempotency_and_id_zero_pagination(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "idem.sqlite"
            init_db(dbp)
            con = sqlite3.connect(dbp)
            long_msg = ("Idempotent storage migration test body. " * 20).strip()
            vec = _unit_vec(21)
            con.execute("INSERT INTO chats(id, source, title, n_msgs) VALUES('c1', 'gemini', 'Idem', 1)")
            con.execute("INSERT INTO messages(chat_id, idx, role, text) VALUES('c1', 0, 'user', ?)", (long_msg,))
            chs = chunk_messages([("user", long_msg)], chat_title="Idem")
            # Explicitly insert chunk with id=0 to verify keyset pagination doesn't skip id=0
            con.execute(
                "INSERT INTO chunks(id, chat_id, idx, text, emb) VALUES(0, 'c1', 0, ?, ?)",
                (chs[0], vec.astype("<f4").tobytes()),
            )
            con.execute("INSERT INTO chunks_fts(rowid, text, chat_id) VALUES(0, ?, 'c1')", (chs[0],))
            con.commit()
            con.close()

            first = optimize_database(dbp, compress_messages=True, dedup_chunks=True, prune_kg=False)
            self.assertEqual(first["embeddings_migrated"], 1)
            self.assertEqual(first["embeddings_split"], 1)
            self.assertEqual(first["messages_compressed"], 1)
            self.assertEqual(first["chunks_deduped"], 1)

            # Second run must be completely idempotent
            second = optimize_database(dbp, compress_messages=True, dedup_chunks=True, prune_kg=False)
            self.assertEqual(second["embeddings_migrated"], 0)
            self.assertEqual(second["embeddings_split"], 0)
            self.assertEqual(second["messages_compressed"], 0)
            self.assertEqual(second["chunks_deduped"], 0)
            self.assertEqual(second["page_size_before"], 16384)
            self.assertEqual(second["page_size_after"], 16384)

    def test_rollback_safety_on_mid_migration_error(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "rollback.sqlite"
            init_db(dbp)
            con = sqlite3.connect(dbp)
            con.execute("INSERT INTO chats(id, source, title) VALUES('c1', 'gemini', 'RB')")
            con.execute("INSERT INTO messages(chat_id, idx, role, text) VALUES('c1', 0, 'user', ?)", ("x" * 300,))
            con.commit()
            con.close()

            def _boom(c, dry_run=False):
                c.execute("UPDATE chats SET title = 'UNCOMMITTED_DIRTY' WHERE id = 'c1'")
                raise RuntimeError("injected migration failure")

            with patch("ctx.storage_migrate._compress_messages", side_effect=_boom):
                with self.assertRaises(RuntimeError):
                    optimize_database(dbp, compress_messages=True, prune_kg=False, page_size_16k=False)

            # Uncommitted change must have been rolled back
            con = sqlite3.connect(dbp)
            try:
                title = con.execute("SELECT title FROM chats WHERE id = 'c1'").fetchone()[0]
                self.assertEqual(title, "RB")
            finally:
                con.close()


class TestIndexGuardAudit(unittest.TestCase):
    def test_empty_db_safety_without_prior_ensure_schema(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "bare.sqlite"
            con = sqlite3.connect(dbp)
            try:
                guard = IndexProvenanceGuard(con)
                # Empty DB without any tables yet
                audit = guard.audit_dual_index()
                self.assertTrue(audit["healthy"])
                self.assertEqual(audit["chunks_count"], 0)

                prov = guard.check_provenance("BAAI/bge-small-en-v1.5", 384)
                self.assertFalse(prov["ok"])
                self.assertFalse(prov["provenance_recorded"])
                self.assertFalse(prov["rebuild_recommended"])
                self.assertEqual(prov["embedded_chunks"], 0)

                rep = guard.repair_orphans()
                self.assertEqual(rep["removed_orphan_chunks"], 0)

                bf = guard.backfill_chunk_hashes("BAAI/bge-small-en-v1.5")
                self.assertEqual(bf["backfilled"], 0)

                reb = guard.rebuild_fts_index()
                self.assertFalse(reb["rebuilt"])

                # record_model_provenance auto-creates index_meta if missing
                rec = guard.record_model_provenance("BAAI/bge-small-en-v1.5", 384, "int8")
                self.assertFalse(rec["changed"])
                prov2 = guard.check_provenance("BAAI/bge-small-en-v1.5", 384)
                self.assertTrue(prov2["ok"])
            finally:
                con.close()

    def test_provenance_mismatch_and_split_embeddings_detection(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "split_prov.sqlite"
            init_db(dbp)
            con = sqlite3.connect(dbp)
            try:
                guard = IndexProvenanceGuard(con)
                guard.ensure_schema()
                guard.record_model_provenance("model-A", 384, "int8")

                con.execute("INSERT INTO chats(id, source, title) VALUES('c1', 'gemini', 'Split')")
                emb = encode_emb_i8(_unit_vec(31))
                cur = con.execute("INSERT INTO chunks(chat_id, idx, text, emb) VALUES('c1', 0, 'alpha', NULL)")
                cid = cur.lastrowid
                # Embedding stored ONLY in v2.3.0 chunk_embeddings table
                con.execute("INSERT INTO chunk_embeddings(chunk_id, emb) VALUES(?, ?)", (cid, emb))
                con.commit()

                # Missing chunk_hashes -> must detect split embedding as stale!
                prov_missing_hash = guard.check_provenance("model-A", 384)
                self.assertEqual(prov_missing_hash["embedded_chunks"], 1)
                self.assertTrue(prov_missing_hash["stale_embeddings"])
                self.assertEqual(prov_missing_hash["stale_embedding_count"], 1)
                self.assertFalse(prov_missing_hash["ok"])

                # After backfilling hashes with model-A -> provenance is healthy
                guard.backfill_chunk_hashes("model-A")
                prov_ok = guard.check_provenance("model-A", 384)
                self.assertTrue(prov_ok["ok"])
                self.assertEqual(prov_ok["embedded_chunks"], 1)
                self.assertEqual(prov_ok["stale_embedding_count"], 0)

                # Model mismatch -> flagged
                prov_bad_model = guard.check_provenance("model-B", 384)
                self.assertFalse(prov_bad_model["ok"])
                self.assertFalse(prov_bad_model["model_matches"])
                self.assertTrue(prov_bad_model["rebuild_recommended"])
                self.assertEqual(prov_bad_model["stale_embedding_count"], 1)

                # Dimension mismatch -> flagged
                prov_bad_dim = guard.check_provenance("model-A", 768)
                self.assertFalse(prov_bad_dim["ok"])
                self.assertFalse(prov_bad_dim["dim_matches"])
                self.assertTrue(prov_bad_dim["rebuild_recommended"])
            finally:
                con.close()

    def test_rebuild_fts_and_backfill_hashes_preserve_span_deduped_chunks(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "dedup_guard.sqlite"
            init_db(dbp)
            con = sqlite3.connect(dbp)
            long_msg = ("Superconductivity and topological qubits discussion. " * 10).strip()
            con.execute("INSERT INTO chats(id, source, title, n_msgs) VALUES('c1', 'gemini', 'Qubits', 1)")
            con.execute("INSERT INTO messages(chat_id, idx, role, text) VALUES('c1', 0, 'user', ?)", (long_msg,))
            chs = chunk_messages([("user", long_msg)], chat_title="Qubits")
            con.execute(
                "INSERT INTO chunks(chat_id, idx, text, emb) VALUES('c1', 0, ?, ?)",
                (chs[0], _unit_vec(41).astype("<f4").tobytes()),
            )
            con.execute("INSERT INTO chunks_fts(rowid, text, chat_id) VALUES(1, ?, 'c1')", (chs[0],))
            con.commit()
            con.close()

            # Compress messages + dedup chunks (chunks.text becomes '')
            optimize_database(dbp, compress_messages=True, dedup_chunks=True, prune_kg=False)

            con = sqlite3.connect(dbp)
            try:
                guard = IndexProvenanceGuard(con)
                guard.ensure_schema()

                # rebuild_fts_index must reconstruct span-deduped text, NOT wipe FTS5
                reb = guard.rebuild_fts_index()
                self.assertTrue(reb["rebuilt"])
                self.assertEqual(reb["chunks_count"], 1)
                hits = con.execute(
                    "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'topological'"
                ).fetchall()
                self.assertEqual(len(hits), 1)

                # backfill_chunk_hashes must hash the reconstructed text, NOT ''
                bf = guard.backfill_chunk_hashes("model-A")
                self.assertEqual(bf["backfilled"], 1)
                stored_sha = con.execute("SELECT sha256 FROM chunk_hashes WHERE chunk_id = 1").fetchone()[0]
                expected_sha = hashlib.sha256(chs[0].encode("utf-8")).hexdigest()
                self.assertEqual(stored_sha, expected_sha)
            finally:
                con.close()

    def test_atomic_replace_and_repair_orphans(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "atomic.sqlite"
            init_db(dbp)
            con = sqlite3.connect(dbp)
            try:
                guard = IndexProvenanceGuard(con)
                guard.ensure_schema()
                con.execute("INSERT INTO chats(id, source, title) VALUES('c1', 'gemini', 'Atomic')")
                con.commit()

                emb1 = encode_emb_i8(_unit_vec(51))
                emb2 = encode_emb_i8(_unit_vec(52))

                # Initial atomic insert
                r1 = guard.atomic_replace_chat_chunks(
                    "c1",
                    [(0, "first chunk alpha", emb1), (1, "second chunk beta", emb2)],
                    model_id="m1",
                )
                self.assertEqual(r1["inserted"], 2)
                self.assertEqual(r1["deleted"], 0)
                self.assertTrue(guard.audit_dual_index()["healthy"])

                # Re-running with identical chunks skips all without churn
                r2 = guard.atomic_replace_chat_chunks(
                    "c1",
                    [(0, "first chunk alpha", emb1), (1, "second chunk beta", emb2)],
                    model_id="m1",
                )
                self.assertEqual(r2["skipped_unchanged"], 2)
                self.assertEqual(r2["inserted"], 0)
                self.assertEqual(r2["deleted"], 0)

                # Partial replacement inside an outer transaction (tests nested savepoint)
                con.execute("BEGIN")
                r3 = guard.atomic_replace_chat_chunks(
                    "c1",
                    [(0, "first chunk alpha", emb1), (1, "updated chunk gamma", emb2)],
                    model_id="m1",
                )
                con.commit()
                self.assertEqual(r3["skipped_unchanged"], 1)
                self.assertEqual(r3["deleted"], 1)
                self.assertEqual(r3["inserted"], 1)
                self.assertTrue(guard.audit_dual_index()["healthy"])

                # FTS search reflects replacement (beta gone, gamma present)
                self.assertEqual(
                    len(con.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'beta'").fetchall()),
                    0,
                )
                self.assertEqual(
                    len(con.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'gamma'").fetchall()),
                    1,
                )

                # Create orphan chat chunks + split embedding + hash, then repair_orphans
                guard.atomic_replace_chat_chunks("ghost_chat", [(0, "orphan delta", emb1)], model_id="m1")
                ghost_cid = con.execute("SELECT id FROM chunks WHERE chat_id='ghost_chat'").fetchone()[0]
                con.execute("INSERT OR REPLACE INTO chunk_embeddings(chunk_id, emb) VALUES(?, ?)", (ghost_cid, emb1))
                con.commit()

                audit_before = guard.audit_dual_index()
                self.assertFalse(audit_before["healthy"])
                self.assertEqual(audit_before["orphan_chunks_count"], 1)

                rep = guard.repair_orphans()
                self.assertEqual(rep["removed_orphan_chunks"], 1)
                self.assertEqual(rep["removed_fts_entries"], 1)
                self.assertEqual(rep["affected_chat_ids"], ["ghost_chat"])
                self.assertEqual(
                    con.execute("SELECT COUNT(*) FROM chunk_embeddings WHERE chunk_id=?", (ghost_cid,)).fetchone()[0],
                    0,
                )
                self.assertTrue(guard.audit_dual_index()["healthy"])
            finally:
                con.close()


if __name__ == "__main__":
    unittest.main()

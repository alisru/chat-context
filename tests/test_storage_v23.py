"""Unit tests for Chat Context v2.3.0 storage codec, embed updates, and migration engine."""
from __future__ import annotations

import io
import json
import sqlite3
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np

from ctx.db import init_db
from ctx.embed import (
    CHUNK_CHARS,
    chunk_messages,
    chunk_messages_with_spans,
    dequantize_int8,
    dequantize_int8_symmetric,
    insert_chat_chunks,
    invalidate_vectors_cache,
    load_chat_vectors,
    quantize_int8,
    quantize_int8_symmetric,
)
from ctx.storage_codec import (
    EMB_BYTES_F16,
    EMB_BYTES_F32,
    EMB_BYTES_I8_F16,
    EMB_BYTES_I8_LEGACY,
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
    fwht_block_384,
    ifwht_block_384,
    reconstruct_chunks,
)
from ctx.storage_migrate import main as migrate_cli_main
from ctx.storage_migrate import optimize_database


def _rand_unit_vecs(n: int, seed: int = 42) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal((n, EMB_DIM)).astype(np.float32)
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    return v


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


class TestEmbeddingCodec(unittest.TestCase):
    def test_encode_decode_i8_precision_and_zero_norm(self):
        vecs = _rand_unit_vecs(200, seed=101)
        cosines = []
        for v in vecs:
            blob = encode_emb_i8(v)
            self.assertEqual(len(blob), EMB_BYTES_I8_SYM)
            dec = decode_emb_blob(blob)
            self.assertEqual(dec.shape, (EMB_DIM,))
            self.assertEqual(dec.dtype, np.float32)
            cosines.append(_cosine(v, dec))
        self.assertGreater(min(cosines), 0.999)
        self.assertGreater(float(np.mean(cosines)), 0.9997)

        # Zero-norm safety
        zero = np.zeros(EMB_DIM, dtype=np.float32)
        zblob = encode_emb_i8(zero)
        self.assertEqual(len(zblob), EMB_BYTES_I8_SYM)
        scale = struct.unpack_from("<f", zblob, 0)[0]
        self.assertEqual(scale, 0.0)
        zdec = decode_emb_blob(zblob)
        np.testing.assert_array_equal(zdec, zero)

    def test_decode_all_formats_and_batch_paths(self):
        vecs = _rand_unit_vecs(10, seed=202)

        # Build one blob of each supported format
        b_i8_sym = encode_emb_i8(vecs[0])
        scale0 = np.float16(float(np.max(np.abs(vecs[1]))) / 127.0)
        q1 = np.clip(np.rint(vecs[1] / float(scale0)), -127, 127).astype(np.int8)
        b_i8_f16 = np.array([scale0], dtype="<f2").tobytes() + q1.tobytes()
        b_f32 = vecs[2].astype("<f4").tobytes()
        b_f16 = vecs[3].astype("<f2").tobytes()
        b_legacy = quantize_int8(vecs[4]).tobytes()

        self.assertEqual(len(b_i8_sym), EMB_BYTES_I8_SYM)
        self.assertEqual(len(b_i8_f16), EMB_BYTES_I8_F16)
        self.assertEqual(len(b_f32), EMB_BYTES_F32)
        self.assertEqual(len(b_f16), EMB_BYTES_F16)
        self.assertEqual(len(b_legacy), EMB_BYTES_I8_LEGACY)

        # Single decode + memoryview support
        self.assertGreater(_cosine(vecs[0], decode_emb_blob(memoryview(b_i8_sym))), 0.999)
        self.assertGreater(_cosine(vecs[1], decode_emb_blob(b_i8_f16)), 0.999)
        np.testing.assert_allclose(decode_emb_blob(b_f32), vecs[2], atol=1e-6)
        self.assertGreater(_cosine(vecs[3], decode_emb_blob(b_f16)), 0.9999)
        self.assertGreater(_cosine(vecs[4], decode_emb_blob(b_legacy)), 0.99)

        with self.assertRaises(ValueError):
            decode_emb_blob(b"short")

        # Fast path: all 388 bytes
        blobs_388 = [encode_emb_i8(v) for v in vecs]
        mat_388, valid_388 = decode_emb_batch(blobs_388)
        self.assertEqual(mat_388.shape, (10, EMB_DIM))
        self.assertTrue(np.all(valid_388))
        for i in range(10):
            self.assertGreater(_cosine(vecs[i], mat_388[i]), 0.999)

        # Fast path: all 1536 bytes
        blobs_f32 = [v.astype("<f4").tobytes() for v in vecs]
        mat_f32, valid_f32 = decode_emb_batch(blobs_f32)
        self.assertTrue(np.all(valid_f32))
        np.testing.assert_allclose(mat_f32, vecs, atol=1e-6)

        # Mixed formats + invalid entries
        mixed = [b_i8_sym, b_i8_f16, b_f32, b_f16, b_legacy, b"", None, b"bad"]
        mat_m, valid_m = decode_emb_batch(mixed)
        self.assertEqual(mat_m.shape, (8, EMB_DIM))
        np.testing.assert_array_equal(valid_m, [True, True, True, True, True, False, False, False])
        for i in range(5):
            self.assertGreater(_cosine(vecs[i], mat_m[i]), 0.99)
        np.testing.assert_array_equal(mat_m[5], np.zeros(EMB_DIM, dtype=np.float32))

        # Empty batch
        mat_e, valid_e = decode_emb_batch([])
        self.assertEqual(mat_e.shape, (0, EMB_DIM))
        self.assertEqual(valid_e.shape, (0,))


class TestExplorerGemFWHTResidual(unittest.TestCase):
    def test_fwht_orthogonality_and_invertibility(self):
        vecs = _rand_unit_vecs(16, seed=303)
        t_vecs = fwht_block_384(vecs, seed=777)
        self.assertEqual(t_vecs.shape, vecs.shape)

        # Norm preservation
        orig_norms = np.linalg.norm(vecs, axis=1)
        trans_norms = np.linalg.norm(t_vecs, axis=1)
        np.testing.assert_allclose(trans_norms, orig_norms, atol=1e-5)

        # Pairwise inner-product preservation (strict orthogonality)
        gram_orig = vecs @ vecs.T
        gram_trans = t_vecs @ t_vecs.T
        np.testing.assert_allclose(gram_trans, gram_orig, atol=1e-5)

        # Exact inverse
        inv = ifwht_block_384(t_vecs, seed=777)
        np.testing.assert_allclose(inv, vecs, atol=1e-5)

        # 1D parity and seed determinism
        v0 = vecs[0]
        np.testing.assert_allclose(fwht_block_384(v0, seed=777), t_vecs[0], atol=1e-6)
        self.assertFalse(np.allclose(fwht_block_384(v0, seed=777), fwht_block_384(v0, seed=888)))

    def test_chunk_residual_int4_roundtrip(self):
        rng = np.random.default_rng(404)
        chat_vec = _rand_unit_vecs(1, seed=405)[0]
        # Correlated chunk vectors (typical cosine ~0.75-0.90 with parent chat)
        cosines = []
        for _ in range(50):
            noise = rng.standard_normal(EMB_DIM).astype(np.float32)
            noise /= np.linalg.norm(noise)
            chunk_vec = 0.8 * chat_vec + 0.6 * noise
            chunk_vec /= np.linalg.norm(chunk_vec)

            blob = encode_chunk_residual_int4(chunk_vec, chat_vec, seed=777)
            self.assertEqual(len(blob), EMB_BYTES_RES_INT4)
            dec = decode_chunk_residual_int4(blob, chat_vec, seed=777)
            self.assertEqual(dec.shape, (EMB_DIM,))
            cosines.append(_cosine(chunk_vec, dec))

        self.assertGreater(min(cosines), 0.97)
        self.assertGreater(float(np.mean(cosines)), 0.985)

        # Exact zero residual when chunk_vec == chat_vec
        same_blob = encode_chunk_residual_int4(chat_vec, chat_vec, seed=777)
        self.assertEqual(len(same_blob), EMB_BYTES_RES_INT4)
        same_dec = decode_chunk_residual_int4(same_blob, chat_vec, seed=777)
        self.assertGreater(_cosine(chat_vec, same_dec), 0.9999)


class TestTextCodec(unittest.TestCase):
    def test_compress_decompress_mixed_and_unicode(self):
        short = "Hello world"
        self.assertIsInstance(compress_text(short), str)
        self.assertEqual(compress_text(short), short)
        self.assertEqual(decompress_text(short), short)

        long_txt = (
            "Chat Context v2.3.0 lossless zlib text compression test — "
            "unicode café, 日本語, and rocket 🚀. " * 20
        )
        comp = compress_text(long_txt)
        self.assertIsInstance(comp, bytes)
        self.assertTrue(comp.startswith(TEXT_ZLIB_MAGIC))
        self.assertLess(len(comp), len(long_txt.encode("utf-8")))
        self.assertEqual(decompress_text(comp), long_txt)
        self.assertEqual(decompress_text(memoryview(comp)), long_txt)
        self.assertEqual(decompress_text(None), "")
        self.assertEqual(decompress_text(b"plain utf8 bytes"), "plain utf8 bytes")


class TestEmbedAndSpans(unittest.TestCase):
    def test_quantize_int8_symmetric(self):
        vecs = _rand_unit_vecs(32, seed=505)
        vecs[0] = 0.0  # include zero vector
        q, scales = quantize_int8_symmetric(vecs)
        self.assertEqual(q.dtype, np.int8)
        self.assertEqual(scales.dtype, np.float32)
        self.assertEqual(scales.shape, (32,))
        self.assertEqual(scales[0], 0.0)
        dec = dequantize_int8_symmetric(q, scales)
        np.testing.assert_array_equal(dec[0], np.zeros(EMB_DIM, dtype=np.float32))
        for i in range(1, 32):
            self.assertGreater(_cosine(vecs[i], dec[i]), 0.999)

        # Backward-compatible quantize_int8 / dequantize_int8
        q_leg = quantize_int8(vecs[1])
        self.assertEqual(q_leg.dtype, np.int8)
        self.assertGreater(_cosine(vecs[1], dequantize_int8(q_leg)), 0.99)

    def test_chunk_messages_with_spans_exact_match_and_reconstruction(self):
        msgs = [
            ("user", "First short question about SQLite storage.\n\nSecond paragraph in message 0."),
            ("assistant", "A" * (CHUNK_CHARS + 420) + "\n\nTrailing paragraph after huge block."),
            ("user", "Follow-up question with unicode: αβγδ."),
            ("assistant", "Concise answer."),
        ]
        for title in ("Storage Optimization Plan", "", "X" * 130):
            plain = chunk_messages(msgs, chat_title=title)
            spanned = chunk_messages_with_spans(msgs, chat_title=title)
            self.assertEqual([s[0] for s in spanned], plain)
            self.assertGreater(len(spanned), 2)

            # Verify DB reconstruction from span pointers with compressed messages
            with tempfile.TemporaryDirectory() as td:
                dbp = Path(td) / "span.sqlite"
                init_db(dbp)
                con = sqlite3.connect(dbp)
                try:
                    existing_cols = {r[1] for r in con.execute("PRAGMA table_info(chunks)")}
                    for col in ("m_start", "c_start", "m_end", "c_end"):
                        if col not in existing_cols:
                            con.execute(f"ALTER TABLE chunks ADD COLUMN {col} INTEGER")
                    con.execute(
                        "INSERT INTO chats(id, source, title, n_msgs) VALUES(?, ?, ?, ?)",
                        ("c1", "gemini", title, len(msgs)),
                    )
                    for idx, (role, txt) in enumerate(msgs):
                        con.execute(
                            "INSERT INTO messages(chat_id, idx, role, text) VALUES(?, ?, ?, ?)",
                            ("c1", idx, role, compress_text(txt)),
                        )
                    cids = []
                    for idx, (_ctext, ms, cs, me, ce) in enumerate(spanned):
                        cur = con.execute(
                            "INSERT INTO chunks(chat_id, idx, text, m_start, c_start, m_end, c_end) "
                            "VALUES(?, ?, '', ?, ?, ?, ?)",
                            ("c1", idx, ms, cs, me, ce),
                        )
                        cids.append(cur.lastrowid)
                    con.commit()

                    reconstructed = reconstruct_chunks(con, cids)
                    self.assertEqual([reconstructed[cid] for cid in cids], plain)
                finally:
                    con.close()

    def test_insert_chat_chunks_and_load_chat_vectors_multiformat(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "embed.sqlite"
            init_db(dbp)
            con = sqlite3.connect(dbp)
            con.row_factory = sqlite3.Row
            try:
                vecs = _rand_unit_vecs(6, seed=606)
                # Insert chats with mixed embedding formats
                blobs = {
                    "c_388": encode_emb_i8(vecs[0]),
                    "c_1536": vecs[1].astype("<f4").tobytes(),
                    "c_768": vecs[2].astype("<f2").tobytes(),
                    "c_384": quantize_int8(vecs[3]).tobytes(),
                    "c_empty": b"",
                }
                for cid, emb in blobs.items():
                    con.execute(
                        "INSERT INTO chats(id, source, title, emb) VALUES(?, ?, ?, ?)",
                        (cid, "gemini", cid, emb),
                    )
                insert_chat_chunks(con, "c_388", ["chunk zero", "chunk one"], vecs[4:6])
                con.commit()

                # Verify chunks.emb stored as 388-byte int8_sym_v1
                c_rows = con.execute(
                    "SELECT COALESCE(ce.emb, c.emb) AS emb "
                    "FROM chunks c LEFT JOIN chunk_embeddings ce ON ce.chunk_id = c.id "
                    "WHERE c.chat_id='c_388' ORDER BY c.idx"
                ).fetchall()
                self.assertEqual(len(c_rows), 2)
                for i, r in enumerate(c_rows):
                    self.assertEqual(len(r["emb"]), EMB_BYTES_I8_SYM)
                    self.assertGreater(_cosine(vecs[4 + i], decode_emb_blob(r["emb"])), 0.999)

                # Verify load_chat_vectors decodes all valid formats
                invalidate_vectors_cache()
                ids, mat = load_chat_vectors(con, rev=99)
                self.assertEqual(set(ids), {"c_388", "c_1536", "c_768", "c_384"})
                self.assertEqual(mat.shape, (4, EMB_DIM))
                by_id = {cid: mat[i] for i, cid in enumerate(ids)}
                self.assertGreater(_cosine(vecs[0], by_id["c_388"]), 0.999)
                np.testing.assert_allclose(by_id["c_1536"], vecs[1], atol=1e-6)
                self.assertGreater(_cosine(vecs[2], by_id["c_768"]), 0.9999)
                self.assertGreater(_cosine(vecs[3], by_id["c_384"]), 0.99)
            finally:
                con.close()


class TestStorageMigration(unittest.TestCase):
    def _build_populated_db(self, db_path: Path, n_chats: int = 60, msgs_per_chat: int = 12):
        init_db(db_path)
        con = sqlite3.connect(db_path)
        rng_vecs = _rand_unit_vecs(n_chats * msgs_per_chat, seed=707)
        orig_messages: dict[tuple[str, int], str] = {}
        orig_chunks: dict[int, tuple[str, np.ndarray]] = {}

        v_idx = 0
        for c in range(n_chats):
            cid = f"chat_{c:03d}"
            title = f"Architecture Session {c}"
            msgs = []
            for m in range(msgs_per_chat):
                role = "user" if m % 2 == 0 else "assistant"
                body = (
                    f"Message {m} of chat {c}: discussing WAL-safe SQLite storage, "
                    f"per-vector symmetric int8 embeddings, and lossless zlib compression "
                    f"for reproducible retrieval benchmarks. " * 6
                )
                msgs.append((role, body))
                orig_messages[(cid, m)] = body

            chat_vec = rng_vecs[v_idx]
            con.execute(
                "INSERT INTO chats(id, source, title, n_msgs, emb) VALUES(?, ?, ?, ?, ?)",
                (cid, "gemini", title, len(msgs), chat_vec.astype("<f4").tobytes()),
            )
            for idx, (role, body) in enumerate(msgs):
                con.execute(
                    "INSERT INTO messages(chat_id, idx, role, text) VALUES(?, ?, ?, ?)",
                    (cid, idx, role, body),
                )
            chs = chunk_messages(msgs, chat_title=title)
            for cidx, ctext in enumerate(chs):
                vec = rng_vecs[v_idx % len(rng_vecs)]
                v_idx += 1
                cur = con.execute(
                    "INSERT INTO chunks(chat_id, idx, text, emb) VALUES(?, ?, ?, ?)",
                    (cid, cidx, ctext, vec.astype("<f4").tobytes()),
                )
                con.execute(
                    "INSERT INTO chunks_fts(rowid, text, chat_id) VALUES(?, ?, ?)",
                    (cur.lastrowid, ctext, cid),
                )
                orig_chunks[cur.lastrowid] = (ctext, vec)
        con.commit()
        con.close()
        return orig_messages, orig_chunks

    def test_optimize_database_shrinks_and_preserves_zero_data_loss(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "chats.sqlite"
            orig_messages, orig_chunks = self._build_populated_db(dbp)

            # Dry run must not mutate DB
            dry_stats = optimize_database(
                dbp,
                quantize_embeddings=True,
                split_embeddings=True,
                compress_messages=True,
                dedup_chunks=True,
                prune_kg=True,
                fts_optimize=True,
                page_size_16k=True,
                dry_run=True,
            )
            self.assertTrue(dry_stats["dry_run"])
            self.assertEqual(dry_stats["embeddings_migrated"], len(orig_chunks))
            self.assertEqual(dry_stats["messages_compressed"], len(orig_messages))
            self.assertEqual(dry_stats["page_size_before"], dry_stats["page_size_after"])

            # Full optimization
            stats = optimize_database(
                dbp,
                quantize_embeddings=True,
                split_embeddings=True,
                compress_messages=True,
                dedup_chunks=True,
                prune_kg=True,
                fts_optimize=True,
                page_size_16k=True,
                dry_run=False,
            )
            for key in (
                "before_mb",
                "after_mb",
                "saved_mb",
                "saved_pct",
                "embeddings_migrated",
                "messages_compressed",
                "kg_pruned",
                "page_size_before",
                "page_size_after",
            ):
                self.assertIn(key, stats)

            self.assertEqual(stats["page_size_after"], 16384)
            self.assertEqual(stats["embeddings_migrated"], len(orig_chunks))
            self.assertEqual(stats["embeddings_split"], len(orig_chunks))
            self.assertEqual(stats["messages_compressed"], len(orig_messages))
            self.assertEqual(stats["chunks_deduped"], len(orig_chunks))
            self.assertGreater(stats["saved_mb"], 0.0)
            self.assertGreater(stats["saved_pct"], 40.0)

            # Verify zero data loss across messages, chunks, embeddings, and FTS5
            con = sqlite3.connect(dbp)
            try:
                self.assertEqual(con.execute("PRAGMA page_size").fetchone()[0], 16384)
                self.assertEqual(con.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")

                # 1. Every message decompresses losslessly
                for chat_id, idx, val in con.execute("SELECT chat_id, idx, text FROM messages").fetchall():
                    self.assertIsInstance(val, bytes)
                    self.assertTrue(val.startswith(TEXT_ZLIB_MAGIC))
                    self.assertEqual(decompress_text(val), orig_messages[(chat_id, idx)])

                # 2. Every chunk reconstructs bit-identically via reconstruct_chunks
                reconstructed = reconstruct_chunks(con, list(orig_chunks.keys()))
                self.assertEqual(len(reconstructed), len(orig_chunks))
                for cid, (orig_text, _orig_vec) in orig_chunks.items():
                    self.assertEqual(reconstructed[cid], orig_text)

                # 3. Every split embedding is 388B int8_sym_v1 with cosine > 0.999
                null_inline = con.execute("SELECT count(*) FROM chunks WHERE emb IS NOT NULL").fetchone()[0]
                self.assertEqual(null_inline, 0)
                ce_rows = con.execute("SELECT chunk_id, emb FROM chunk_embeddings").fetchall()
                self.assertEqual(len(ce_rows), len(orig_chunks))
                for cid, blob in ce_rows:
                    self.assertEqual(len(blob), EMB_BYTES_I8_SYM)
                    dec = decode_emb_blob(blob)
                    self.assertGreater(_cosine(orig_chunks[cid][1], dec), 0.999)

                # 4. FTS5 search still returns matches
                fts_hits = con.execute(
                    "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'symmetric'"
                ).fetchall()
                self.assertGreater(len(fts_hits), 0)
            finally:
                con.close()

            # CLI dry-run smoke test
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = migrate_cli_main(["--db", str(dbp), "--dry-run"])
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["page_size_after"], 16384)
            self.assertEqual(parsed["embeddings_migrated"], 0)



    def test_api_chat_and_chunk_on_compressed_db(self):
        """Regression test: /api/chat/{cid} and /api/chunk/{id} return HTTP 200 JSON on a --compress-messages + --dedup-chunks DB."""
        from fastapi.testclient import TestClient
        import ctx.db as db_mod
        import ctx.server as srv_mod
        from ctx.storage_migrate import optimize_database

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "compressed_api.sqlite"
            db_mod.init_db(db_path=db_path)
            con = db_mod.connect(db_path=db_path)
            long_msg = ("Detailed architecture discussion about SQLite WAL and PDX-LM4. " * 20).strip()
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("claude-test-1", "claude", "Compressed Chat Test", "2026-12-10T00:00:00Z", "2026-12-10T01:00:00Z", 2, "https://claude.ai/chat/1"),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                ("claude-test-1", 0, "user", "2026-12-10T00:00:00Z", long_msg),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                ("claude-test-1", 1, "assistant", "2026-12-10T00:01:00Z", "Response: " + long_msg),
            )
            from ctx.embed import chunk_messages
            chunks = chunk_messages([("user", long_msg), ("assistant", "Response: " + long_msg)], chat_title="Compressed Chat Test")
            for idx, ctext in enumerate(chunks):
                con.execute(
                    "INSERT INTO chunks (chat_id, idx, text, emb) VALUES (?, ?, ?, ?)",
                    ("claude-test-1", idx, ctext, np.zeros(384, dtype=np.float32).tobytes()),
                )
            con.commit()
            con.close()

            res = optimize_database(db_path, compress_messages=True, dedup_chunks=True, prune_kg=False)
            self.assertGreaterEqual(res["messages_compressed"], 2)

            orig_db_path = db_mod.DB_PATH
            orig_srv_db = srv_mod.DB_PATH
            try:
                db_mod.DB_PATH = db_path
                srv_mod.DB_PATH = db_path
                client = TestClient(srv_mod.app)
                r_chat = client.get("/api/chat/claude-test-1")
                self.assertEqual(r_chat.status_code, 200, r_chat.text)
                body = r_chat.json()
                self.assertEqual(len(body["messages"]), 2)
                self.assertIsInstance(body["messages"][0]["text"], str)
                self.assertEqual(body["messages"][0]["text"], long_msg)

                r_chunk = client.get("/api/chunk/1")
                self.assertEqual(r_chunk.status_code, 200, r_chunk.text)
                cbody = r_chunk.json()
                self.assertIn("Detailed architecture discussion", cbody["text"])
            finally:
                db_mod.DB_PATH = orig_db_path
                srv_mod.DB_PATH = orig_srv_db


if __name__ == "__main__":
    unittest.main()

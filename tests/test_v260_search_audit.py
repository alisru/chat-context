"""Audit & regression tests for Search Engine, Fusion Search, PDX Index, and Topic Matcher (v2.6.0)."""
from __future__ import annotations

import json
import math
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np

from ctx.fusion_search import FourArmFusionEngine, parse_iso_timestamp, sanitize_fts5_query
from ctx.pdx_index import CoarseChunkTree49, IncrementalPDXIndex, encode_i8s_blob
from ctx.search_engine import ProductionSearchEngine, _parse_ts, check_qpp_abstention, expand_fts_text
from ctx.storage_codec import TEXT_ZLIB_MAGIC, compress_text, encode_emb_i8
from ctx.topic_matcher import (
    BM25FIndex,
    find_related_chats_sqlite,
    rank_chats_detailed,
    score_dense_abtt_chamfer_csls,
)


def _create_search_db(*, row_factory: bool = True) -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    if row_factory:
        con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE chats (
            id TEXT PRIMARY KEY,
            title TEXT,
            source TEXT,
            updated TEXT,
            n_msgs INTEGER DEFAULT 2,
            topic_id INTEGER,
            workspace TEXT DEFAULT 'default',
            emb BLOB
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT,
            idx INTEGER,
            role TEXT,
            text TEXT
        );
        CREATE TABLE chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT,
            idx INTEGER,
            text TEXT,
            emb BLOB,
            m_start INTEGER,
            c_start INTEGER,
            m_end INTEGER,
            c_end INTEGER
        );
        CREATE TABLE canvases (
            id TEXT PRIMARY KEY,
            chat_id TEXT,
            title TEXT,
            content TEXT,
            type TEXT,
            file_path TEXT,
            workspace TEXT DEFAULT 'default',
            updated TEXT
        );
        CREATE TABLE term_aliases (
            acronym TEXT PRIMARY KEY,
            expansion TEXT,
            source_chat_id TEXT,
            updated_at REAL
        );
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            text, chat_id UNINDEXED, tokenize='porter unicode61'
        );
        CREATE VIRTUAL TABLE canvases_fts USING fts5(
            title, content, chat_id UNINDEXED, tokenize='porter unicode61'
        );
        """
    )
    return con


class TestFTS5AndQueryEdgeCases(unittest.TestCase):
    def setUp(self) -> None:
        self.con = _create_search_db()
        self.con.execute(
            "INSERT INTO chats (id, title, source, updated, workspace) VALUES (?, ?, ?, ?, ?)",
            ("c1", "Quantum Lattice Optimizer", "gemini", "2026-12-01T10:00:00Z", "default"),
        )
        txt = "[user] Optimizing quantum lattice routing with SQLite FTS5 and zero crashes."
        cur = self.con.execute(
            "INSERT INTO chunks (chat_id, idx, text) VALUES (?, ?, ?)",
            ("c1", 0, txt),
        )
        self.con.execute(
            "INSERT INTO chunks_fts (rowid, text, chat_id) VALUES (?, ?, ?)",
            (cur.lastrowid, expand_fts_text(txt), "c1"),
        )
        self.con.commit()

    def tearDown(self) -> None:
        self.con.close()

    def test_adversarial_fts5_queries_do_not_crash(self) -> None:
        engine = ProductionSearchEngine()
        fusion = FourArmFusionEngine(self.con)
        adversarial = [
            "",
            "   ",
            '""',
            '"unclosed quote',
            '"""***^^^:::---',
            "NOT",
            "OR",
            "AND",
            "NEAR",
            "NOT OR AND NEAR",
            "NEAR(quantum lattice, 5)",
            "title:quantum -lattice ^boost*",
            "___ ____ _____",
            "() [] {} <> / \\ | ; , . ! ?",
            "quantum " * 1200,
            " ".join(f"tok{i}" for i in range(600)),
        ]
        for q in adversarial:
            res = engine.search(self.con, q, mode="hybrid", limit=10)
            self.assertIsInstance(res, dict)
            self.assertIn("results", res)
            res_exact = engine.search(self.con, q, mode="exact", limit=10)
            self.assertIsInstance(res_exact, dict)
            f_res = fusion.search(q, limit=10)
            self.assertIsInstance(f_res, list)

    def test_sanitize_fts5_query_underscores_and_cap(self) -> None:
        self.assertEqual(sanitize_fts5_query("___ ____"), "")
        self.assertEqual(sanitize_fts5_query("NOT OR AND NEAR"), "")
        long_q = " ".join(f"word{i}" for i in range(200))
        san = sanitize_fts5_query(long_q)
        self.assertEqual(len(san.split(" OR ")), 32)

    def test_timestamp_parsing_overflow_and_nan(self) -> None:
        self.assertIsNone(parse_iso_timestamp("nan"))
        self.assertIsNone(parse_iso_timestamp("inf"))
        self.assertIsNone(parse_iso_timestamp("99999999999999999999999"))
        self.assertEqual(_parse_ts("nan"), 0.0)
        self.assertEqual(_parse_ts("inf"), 0.0)
        self.assertEqual(_parse_ts(float("nan")), 0.0)

    def test_check_qpp_abstention_handles_nan(self) -> None:
        abstained, metrics = check_qpp_abstention(
            [float("nan"), float("inf")], d_med=0.0, d_sig=0.1, max_eff_cov=0.0, lex_top=0.0
        )
        self.assertTrue(abstained)
        self.assertTrue(math.isfinite(metrics["d_top1"]))


class TestCompressedZlibAndSpanChunks(unittest.TestCase):
    def setUp(self) -> None:
        self.con = _create_search_db()
        rng = np.random.default_rng(7)
        self.v1 = rng.standard_normal(384).astype(np.float32)
        self.v1 /= np.linalg.norm(self.v1)
        self.v2 = rng.standard_normal(384).astype(np.float32)
        self.v2 /= np.linalg.norm(self.v2)

        # Chat 1: zlib-compressed chunks.text + zlib-compressed canvases.content
        long_body = (
            "[user] Hyperbolic manifold navigation for crystalline propulsion telemetry. "
            "Repeated calibration details ensure zlib compression triggers cleanly. " * 6
        )
        comp_body = compress_text(long_body)
        self.assertIsInstance(comp_body, bytes)
        self.assertTrue(comp_body.startswith(TEXT_ZLIB_MAGIC))

        self.con.execute(
            "INSERT INTO chats (id, title, source, updated, workspace, emb) VALUES (?, ?, ?, ?, ?, ?)",
            ("c_zlib", "Hyperbolic Manifold Telemetry", "gemini", "2026-12-05T12:00:00Z", "default", encode_emb_i8(self.v1)),
        )
        cur1 = self.con.execute(
            "INSERT INTO chunks (chat_id, idx, text, emb) VALUES (?, ?, ?, ?)",
            ("c_zlib", 0, comp_body, encode_emb_i8(self.v1)),
        )
        self.rid1 = int(cur1.lastrowid)
        self.con.execute(
            "INSERT INTO chunks_fts (rowid, text, chat_id) VALUES (?, ?, ?)",
            (self.rid1, expand_fts_text(long_body), "c_zlib"),
        )
        self.con.execute(
            "INSERT INTO messages (chat_id, idx, role, text) VALUES (?, ?, ?, ?)",
            ("c_zlib", 0, "user", comp_body),
        )

        canvas_text = "Hyperbolic propulsion design specification canvas content. " * 10
        comp_canvas = compress_text(canvas_text)
        self.assertIsInstance(comp_canvas, bytes)
        cur_cv = self.con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("cv1", "c_zlib", "Propulsion Spec", comp_canvas, "markdown", "default", "2026-12-05T12:00:00Z"),
        )
        self.con.execute(
            "INSERT INTO canvases_fts (rowid, title, content, chat_id) VALUES (?, ?, ?, ?)",
            (cur_cv.lastrowid, "Propulsion Spec", canvas_text, "c_zlib"),
        )

        # Chat 2: span-reconstructed chunk (chunks.text is NULL, messages.text is zlib-compressed)
        span_msg = (
            "Acoustic cavitation harmonics in superconducting niobium resonators. "
            "Extended laboratory notes for lossless zlib storage verification. " * 6
        )
        comp_span_msg = compress_text(span_msg)
        self.assertIsInstance(comp_span_msg, bytes)
        full_block = f"[user] {span_msg}"
        self.con.execute(
            "INSERT INTO chats (id, title, source, updated, workspace, emb) VALUES (?, ?, ?, ?, ?, ?)",
            ("c_span", "Niobium Cavitation Harmonics", "claude", "2026-12-06T12:00:00Z", "default", encode_emb_i8(self.v2)),
        )
        self.con.execute(
            "INSERT INTO messages (chat_id, idx, role, text) VALUES (?, ?, ?, ?)",
            ("c_span", 0, "user", comp_span_msg),
        )
        cur2 = self.con.execute(
            "INSERT INTO chunks (chat_id, idx, text, emb, m_start, c_start, m_end, c_end) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("c_span", 0, None, encode_emb_i8(self.v2), 0, 0, 0, len(full_block)),
        )
        self.rid2 = int(cur2.lastrowid)
        self.con.execute(
            "INSERT INTO chunks_fts (rowid, text, chat_id) VALUES (?, ?, ?, ?)"[:0]
            or "INSERT INTO chunks_fts (rowid, text, chat_id) VALUES (?, ?, ?)",
            (self.rid2, expand_fts_text(full_block), "c_span"),
        )
        self.con.commit()

    def tearDown(self) -> None:
        self.con.close()

    def test_search_engine_decodes_zlib_and_span_chunks(self) -> None:
        engine = ProductionSearchEngine()
        res1 = engine.search(self.con, "crystalline propulsion telemetry", mode="exact", must_contain="calibration")
        self.assertEqual(len(res1["results"]), 1)
        snip1 = res1["results"][0]["snippet"]
        self.assertIn("propulsion", snip1.lower())
        self.assertNotIn("Z6", snip1)
        self.assertNotIn("b'", snip1)

        res2 = engine.search(self.con, "niobium resonators cavitation", mode="exact", must_contain="superconducting")
        self.assertEqual(len(res2["results"]), 1)
        snip2 = res2["results"][0]["snippet"]
        self.assertIn("niobium", snip2.lower())
        self.assertNotIn("Z6", snip2)

    def test_fusion_search_decodes_zlib_and_span_chunks(self) -> None:
        pdx = IncrementalPDXIndex(dim=384, head_dim=64)
        pdx.fit(np.vstack([self.v1, self.v2]), [self.rid1, self.rid2], ["c_zlib", "c_span"], ["default", "default"])
        fusion = FourArmFusionEngine(self.con, pdx_index=pdx)

        hits = fusion.search("crystalline propulsion", query_vec=self.v1, limit=5)
        self.assertTrue(any(h["chat_id"] == "c_zlib" for h in hits))
        for h in hits:
            self.assertNotIn("Z6\\x00", h["snippet"])
            self.assertNotIn("b'Z6", h["snippet"])

        hits_span = fusion.search("niobium cavitation", query_vec=self.v2, limit=5)
        span_hit = next((h for h in hits_span if h["chat_id"] == "c_span"), None)
        self.assertIsNotNone(span_hit)
        self.assertIn("niobium", span_hit["snippet"].lower())

    def test_topic_matcher_decodes_zlib_messages(self) -> None:
        related = find_related_chats_sqlite(self.con, "c_zlib", "", k=5, include_weak=True)
        self.assertIsInstance(related, list)
        for item in related:
            self.assertNotIn("b'Z6", item["why"]["this"])
            self.assertNotIn("b'Z6", item["why"]["other"])


class TestPDXIndexEdgeCases(unittest.TestCase):
    def _rand_vecs(self, n: int, dim: int = 384, seed: int = 123) -> np.ndarray:
        rng = np.random.default_rng(seed)
        v = rng.standard_normal((n, dim)).astype(np.float32) + 0.5
        return v

    def test_pdx_zero_one_and_small_counts(self) -> None:
        for n in (0, 1, 3, 12, 48):
            idx = IncrementalPDXIndex(dim=384, head_dim=64)
            vecs = self._rand_vecs(n) if n > 0 else np.zeros((0, 384), dtype=np.float32)
            cids = list(range(1, n + 1))
            chats = [f"chat_{i}" for i in cids]
            ws = ["work" if i % 2 == 0 else "personal" for i in cids]
            idx.fit(vecs, cids, chats, ws)
            self.assertEqual(idx.size, n)
            self.assertEqual(idx.active_count, n)

            q = vecs[0] if n > 0 else np.ones(384, dtype=np.float32)
            out_cids, out_chats, out_scores, bg = idx.search(q, top_k=10)
            if n == 0:
                self.assertEqual(len(out_cids), 0)
            else:
                self.assertGreaterEqual(len(out_cids), 1)
                self.assertTrue(np.all(np.isfinite(out_scores)))
                self.assertTrue(np.all(np.isfinite(bg)))

    def test_pdx_nan_inf_and_zero_norm_queries(self) -> None:
        idx = IncrementalPDXIndex(dim=384, head_dim=64)
        vecs = self._rand_vecs(20)
        idx.fit(vecs, list(range(20)), [f"c{i}" for i in range(20)])
        # abtt_mean is non-zero because vecs were shifted by +0.5
        self.assertGreater(float(np.linalg.norm(idx.abtt_mean)), 1.0)

        for bad_q in [
            np.zeros(384, dtype=np.float32),
            np.full(384, np.nan, dtype=np.float32),
            np.full(384, np.inf, dtype=np.float32),
            np.ones(128, dtype=np.float32),  # wrong dim
        ]:
            cids, chats, scores, bg = idx.search(bad_q, top_k=5)
            self.assertEqual(len(cids), 0)
            self.assertEqual(chats, [])
            self.assertEqual(len(scores), 0)
            self.assertEqual(len(bg), 0)

    def test_pdx_workspace_filtering_and_all_deleted(self) -> None:
        idx = IncrementalPDXIndex(dim=384, head_dim=64)
        vecs = self._rand_vecs(10)
        ws = ["alpha"] * 5 + ["beta"] * 5
        idx.fit(vecs, list(range(10)), [f"c{i}" for i in range(10)], ws)

        cids_a, _, _, _ = idx.search(vecs[0], top_k=10, workspace="alpha")
        self.assertTrue(all(int(c) < 5 for c in cids_a))

        cids_none, _, _, _ = idx.search(vecs[0], top_k=10, workspace="nonexistent")
        self.assertEqual(len(cids_none), 0)

        idx.delete_ids([0, 1, 2, 3, 4])
        cids_after, _, _, _ = idx.search(vecs[0], top_k=10, workspace="alpha", return_bg_sample=False)
        self.assertEqual(len(cids_after), 0)

    def test_pdx_corrupted_sidecar_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # 1. Bad magic
            p1 = td_p / "bad_magic.pdx2"
            p1.write_bytes(b"NOPE0000")
            with self.assertRaises(ValueError):
                IncrementalPDXIndex.load(p1)

            # 2. Truncated metadata header
            p2 = td_p / "trunc_hdr.pdx2"
            p2.write_bytes(b"PDX2" + struct.pack("<I", 999) + b"{}")
            with self.assertRaises(ValueError):
                IncrementalPDXIndex.load(p2)

            # 3. Invalid JSON / non-dict / wrong version / missing keys
            for name, payload in [
                ("bad_json.pdx2", b"{not valid json"),
                ("list_meta.pdx2", b"[1,2,3]"),
                ("bad_ver.pdx2", json.dumps({"version": 99, "dim": 384, "head_dim": 64}).encode()),
                ("missing_dim.pdx2", json.dumps({"version": 2}).encode()),
            ]:
                px = td_p / name
                px.write_bytes(b"PDX2" + struct.pack("<I", len(payload)) + payload)
                with self.assertRaises(ValueError):
                    IncrementalPDXIndex.load(px)

            # 4. Valid file then corrupted with NaN in abtt_mean and out-of-bounds chat_idx
            idx = IncrementalPDXIndex(dim=384, head_dim=64)
            vecs = self._rand_vecs(8)
            idx.fit(vecs, list(range(8)), [f"c{i}" for i in range(8)])
            good = td_p / "good.pdx2"
            idx.save(good)
            raw = bytearray(good.read_bytes())

            # Truncated payload
            p_trunc = td_p / "trunc_payload.pdx2"
            p_trunc.write_bytes(bytes(raw[:-10]))
            with self.assertRaises(ValueError):
                IncrementalPDXIndex.load(p_trunc)

            # Inject NaN into abtt_mean (right after 8 + meta_len)
            meta_len = struct.unpack_from("<I", raw, 4)[0]
            nan_raw = bytearray(raw)
            nan_raw[8 + meta_len : 8 + meta_len + 4] = struct.pack("<f", float("nan"))
            p_nan = td_p / "nan_params.pdx2"
            p_nan.write_bytes(bytes(nan_raw))
            with self.assertRaises(ValueError):
                IncrementalPDXIndex.load(p_nan)

            # Inject out-of-bounds chat_idx
            oob_raw = bytearray(raw)
            # chat_idx starts at: end - n*(1 + 2 + 4)
            n = 8
            chat_idx_off = len(oob_raw) - n * (1 + 2 + 4)
            oob_raw[chat_idx_off : chat_idx_off + 4] = struct.pack("<i", 99999)
            p_oob = td_p / "oob_chat.pdx2"
            p_oob.write_bytes(bytes(oob_raw))
            with self.assertRaises(ValueError):
                IncrementalPDXIndex.load(p_oob)

    def test_coarse_chunk_tree_49_edge_cases(self) -> None:
        for n in (0, 1, 5, 48):
            tree = CoarseChunkTree49(dim=384)
            if n == 0:
                mat = np.zeros((0, 384), dtype=np.int8)
                sc = np.zeros(0, dtype=np.float32)
            else:
                vecs = self._rand_vecs(n)
                blobs = [encode_i8s_blob(v) for v in vecs]
                sc = np.array([struct.unpack_from("<f", b, 0)[0] for b in blobs], dtype=np.float32)
                mat = np.vstack([np.frombuffer(b, dtype=np.int8, offset=4) for b in blobs])
            tree.fit(mat, sc, list(range(n)), [f"c{i}" for i in range(n)])
            self.assertEqual(tree.size, n)

            q = np.ones(384, dtype=np.float32)
            cids, chats, scores, bg = tree.search(q, top_k=10, probe_cells=6)
            if n == 0:
                self.assertEqual(len(cids), 0)
            else:
                self.assertGreaterEqual(len(cids), 1)
                self.assertTrue(np.all(np.isfinite(scores)))

            # NaN & zero-norm queries return empty
            for bad_q in (np.zeros(384, dtype=np.float32), np.full(384, np.nan, dtype=np.float32)):
                bc, _, _, _ = tree.search(bad_q, top_k=5)
                self.assertEqual(len(bc), 0)


class TestTopicMatcherEdgeCases(unittest.TestCase):
    def test_empty_and_single_chat_db(self) -> None:
        # Empty DB (plain tuple row_factory, no Row)
        con_empty = _create_search_db(row_factory=False)
        self.assertEqual(find_related_chats_sqlite(con_empty, None, "quantum physics", k=5), [])
        self.assertEqual(find_related_chats_sqlite(con_empty, "missing_id", "", k=5), [])
        con_empty.close()

        # Single-chat DB (no Row factory)
        con_single = _create_search_db(row_factory=False)
        con_single.execute(
            "INSERT INTO chats (id, title, source, updated) VALUES (?, ?, ?, ?)",
            ("only_1", "Solo Architecture Notes", "gemini", "2026-12-01T00:00:00Z"),
        )
        con_single.commit()
        self.assertEqual(find_related_chats_sqlite(con_single, "only_1", "", k=5), [])
        res_live = find_related_chats_sqlite(con_single, None, "Solo Architecture Notes", k=5, include_weak=True)
        self.assertEqual(len(res_live), 1)
        self.assertEqual(res_live[0]["id"], "only_1")
        con_single.close()

    def test_missing_optional_tables_db(self) -> None:
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE chats (id TEXT PRIMARY KEY, title TEXT, source TEXT, updated TEXT, topic_id INTEGER, emb BLOB)")
        con.execute("INSERT INTO chats VALUES ('a', 'Alpha System', 'gemini', '2026-12-01', NULL, NULL)")
        con.execute("INSERT INTO chats VALUES ('b', 'Alpha System Overview', 'gemini', '2026-12-02', NULL, NULL)")
        con.commit()
        res = find_related_chats_sqlite(con, "a", "", k=5, include_weak=True)
        self.assertIsInstance(res, list)
        con.close()

    def test_missing_nan_and_mismatched_embeddings_and_stale_df(self) -> None:
        q = {"id": "q", "title": "Quantum Lattice Routing", "messages": ["quantum lattice routing optimizer"]}
        cands = [
            {"id": "c1", "title": "Quantum Lattice Routing Guide", "messages": ["quantum lattice routing details"]},
            {"id": "c2", "title": "Pasta Recipe", "messages": ["boil water and add salt"]},
        ]

        # 1. No embeddings at all
        res_none = rank_chats_detailed(q, cands, embs=None, include_weak=True)
        self.assertEqual(len(res_none), 2)
        self.assertTrue(all(math.isfinite(r["score"]) for r in res_none))

        # 2. NaN / Inf / mismatched-dimension embeddings
        bad_embs = {
            "q": [np.array([1.0, 0.0, 0.0, 0.0])],
            "c1": [np.array([np.nan, np.inf, 0.0, 0.0]), np.array([0.9, 0.1, 0.0, 0.0])],
            "c2": [np.array([1.0, 2.0])],  # wrong dim
        }
        dense_mat, chamfer_mat, centroids = score_dense_abtt_chamfer_csls(
            [{"id": "q", "anchor_toks": set(), "msg_unis": []},
             {"id": "c1", "anchor_toks": set(), "msg_unis": []},
             {"id": "c2", "anchor_toks": set(), "msg_unis": []}],
            bad_embs,
        )
        self.assertTrue(np.all(np.isfinite(dense_mat)))
        self.assertTrue(np.all(np.isfinite(chamfer_mat)))
        self.assertTrue(np.all(np.isfinite(centroids)))

        res_bad = rank_chats_detailed(q, cands, embs=bad_embs, include_weak=True)
        self.assertTrue(all(math.isfinite(r["score"]) for r in res_bad))

        # 3. Stale global_df > global_n does not produce negative IDF or division by zero
        res_stale = rank_chats_detailed(
            q, cands, embs=None, include_weak=True, global_df={"quantum": 999}, global_n=5
        )
        self.assertTrue(all(math.isfinite(r["score"]) for r in res_stale))

    def test_abtt_cache_does_not_leak_between_memory_dbs(self) -> None:
        rng = np.random.default_rng(99)
        v = rng.standard_normal(384).astype(np.float32)

        con1 = _create_search_db()
        con1.execute("INSERT INTO chats (id, title, source, updated, emb) VALUES ('db1_a', 'DB1 Alpha', 'gemini', '2026-12-01', ?)", (encode_emb_i8(v),))
        con1.execute("INSERT INTO chats (id, title, source, updated, emb) VALUES ('db1_b', 'DB1 Beta', 'gemini', '2026-12-02', ?)", (encode_emb_i8(v),))
        con1.commit()
        _ = find_related_chats_sqlite(con1, "db1_a", "", k=5, rev=1, include_weak=True)

        con2 = _create_search_db()
        con2.execute("INSERT INTO chats (id, title, source, updated, emb) VALUES ('db2_x', 'DB2 Gamma', 'gemini', '2026-12-01', ?)", (encode_emb_i8(v),))
        con2.commit()
        res2 = find_related_chats_sqlite(con2, "db2_x", "", k=5, rev=1, include_weak=True)
        self.assertEqual(res2, [])
        con1.close()
        con2.close()


if __name__ == "__main__":
    unittest.main()

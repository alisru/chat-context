"""Comprehensive unit & integration tests for Chat Context v2.3.0:
- IncrementalPDXIndex (PDX-LM4 74B/vec layout, Byte-LUT accuracy, Recall@10, add_batch,
  delete_ids, needs_refit, workspace filter, PDX2 binary sidecar save/load, QPP bg sample,
  Stage-3 multi-format rerank)
- CoarseChunkTree49 (7x7 spherical k-means router, probe search, add_batch, npz save/load)
- ProductionSearchEngine integration (pdx_index + 4-tuple chunk_index scales + multi-format SQL)
- FourArmFusionEngine integration (pdx_index + 388B/386B int8 blobs + omega_tier temporal)
"""

from __future__ import annotations

import os
import sqlite3
import struct
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ctx import db
from ctx.pdx_index import (
    CoarseChunkTree49,
    IncrementalPDXIndex,
    _eval_lut_block,
    decode_emb_blob,
    encode_i8s_blob,
)
from ctx.search_engine import ProductionSearchEngine
from ctx.fusion_search import FourArmFusionEngine, _cosine_blob_similarity


def _make_clustered_vectors(n: int, dim: int = 384, n_clusters: int = 24, seed: int = 1234) -> np.ndarray:
    """Generate realistic clustered unit vectors with a non-zero mean (like BGE embeddings)."""
    rng = np.random.default_rng(seed)
    mean_shift = rng.normal(0.0, 0.35, size=(1, dim)).astype(np.float32)
    centers = rng.normal(0.0, 1.0, size=(n_clusters, dim)).astype(np.float32)
    centers /= np.linalg.norm(centers, axis=1, keepdims=True) + 1e-12
    labels = rng.integers(0, n_clusters, size=n)
    noise = rng.normal(0.0, 0.04, size=(n, dim)).astype(np.float32)
    vecs = centers[labels] + noise + mean_shift
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-12
    return vecs.astype(np.float32)


def _exact_abtt_scores(vecs: np.ndarray, q: np.ndarray, abtt_mean: np.ndarray) -> np.ndarray:
    vc = vecs - abtt_mean
    vu = vc / (np.linalg.norm(vc, axis=1, keepdims=True) + 1e-12)
    qc = q - abtt_mean
    qu = qc / (np.linalg.norm(qc) + 1e-12)
    return (vu @ qu).astype(np.float32)


class TestPDXIndexV23(unittest.TestCase):
    def test_decode_emb_blob_all_formats(self):
        rng = np.random.default_rng(7)
        v = rng.normal(0, 1, 384).astype(np.float32)
        v /= np.linalg.norm(v)

        b_f32 = v.astype("<f4").tobytes()
        b_f16 = v.astype("<f2").tobytes()
        b_i8 = np.clip(np.rint(v * 127.0), -127, 127).astype(np.int8).tobytes()
        b_i8s_388 = encode_i8s_blob(v, use_f16_scale=False)
        b_i8s_386 = encode_i8s_blob(v, use_f16_scale=True)

        self.assertEqual(len(b_f32), 1536)
        self.assertEqual(len(b_f16), 768)
        self.assertEqual(len(b_i8), 384)
        self.assertEqual(len(b_i8s_388), 388)
        self.assertEqual(len(b_i8s_386), 386)

        for name, blob, min_cos in [
            ("f32", b_f32, 0.99999),
            ("f16", b_f16, 0.9999),
            ("i8", b_i8, 0.995),
            ("i8s_388", b_i8s_388, 0.9995),
            ("i8s_386", b_i8s_386, 0.9995),
        ]:
            dec = decode_emb_blob(blob, dim=384)
            self.assertIsNotNone(dec, f"Failed to decode {name}")
            cos = float(np.dot(dec, v) / (np.linalg.norm(dec) * np.linalg.norm(v)))
            self.assertGreater(cos, min_cos, f"Low cosine for {name}: {cos}")

    def test_pdx_fit_byte_lut_accuracy_and_recall10(self):
        n = 1600
        vecs = _make_clustered_vectors(n, dim=384, n_clusters=120, seed=101)
        cids = np.arange(1, n + 1, dtype=np.int64)
        chats = [f"chat_{i % 120}" for i in range(n)]

        idx = IncrementalPDXIndex(dim=384, head_dim=64)
        idx.fit(vecs, cids, chats, db_rev=42)
        self.assertTrue(idx.is_fitted)
        self.assertEqual(idx.bytes_per_vector, 74)
        self.assertEqual(idx.active_count, n)
        self.assertEqual(idx.db_rev, 42)
        self.assertEqual(idx.max_chunk_id, n)

        # Verify Byte-LUT exactness vs explicit dequantization on first 64 vectors
        q = vecs[17]
        q_abtt = (q - idx.abtt_mean) / (np.linalg.norm(q - idx.abtt_mean) + 1e-12)
        q_rot = (q_abtt @ idx.rot).astype(np.float32)
        head_lut, tail_lut = idx._build_luts(q_rot)

        h_lut_scores = _eval_lut_block(head_lut, idx._head_codes[:64])
        t_lut_scores = _eval_lut_block(tail_lut, idx._tail_codes[:64]) * idx._tail_scales[:64].astype(np.float32)

        # Explicitly dequantize head & tail
        h_ref = np.zeros(64, dtype=np.float32)
        for row in range(64):
            s = 0.0
            for j in range(32):
                b = int(idx._head_codes[row, j])
                lo = b & 0x0F
                hi = (b >> 4) & 0x0F
                s += float(q_rot[2 * j] * idx.lm4_centroids[2 * j, lo])
                s += float(q_rot[2 * j + 1] * idx.lm4_centroids[2 * j + 1, hi])
            h_ref[row] = s
        np.testing.assert_allclose(h_lut_scores, h_ref, atol=1e-4)

        t_bits = np.unpackbits(idx._tail_codes[:64], axis=1, bitorder="little").astype(np.float32)
        t_signs = t_bits * 2.0 - 1.0
        t_ref = (t_signs @ q_rot[64:]) * idx._tail_scales[:64].astype(np.float32)
        np.testing.assert_allclose(t_lut_scores, t_ref, atol=1e-4)

        # Recall@10 across 15 queries with Stage-3 rerank via rerank_loader (388B i8s blobs)
        blob_store = {int(cids[i]): encode_i8s_blob(vecs[i]) for i in range(n)}
        recalls_s2 = []
        recalls_s3 = []
        for qi in range(0, 150, 10):
            qv = vecs[qi]
            exact = _exact_abtt_scores(vecs, qv, idx.abtt_mean)
            gt_top10 = set(int(cids[i]) for i in np.argsort(-exact)[:10])

            out_ids_s2, _out_chats, _out_sc, bg = idx.search(qv, top_k=10, keep_frac=0.30, return_bg_sample=True)
            self.assertEqual(len(bg), 256)
            recalls_s2.append(len(gt_top10 & set(out_ids_s2.tolist())) / 10.0)

            out_ids_s3, _, _, _ = idx.search(
                qv,
                rerank_loader=lambda ids: {i: blob_store[i] for i in ids if i in blob_store},
                top_k=10,
                keep_frac=0.30,
                rerank_k=200,
                return_bg_sample=False,
            )
            recalls_s3.append(len(gt_top10 & set(out_ids_s3.tolist())) / 10.0)

        self.assertGreaterEqual(float(np.mean(recalls_s2)), 0.70, f"Stage-2 Recall@10 too low: {recalls_s2}")
        self.assertGreaterEqual(float(np.mean(recalls_s3)), 0.95, f"Stage-3 Recall@10 too low: {recalls_s3}")

    def test_incremental_add_delete_workspace_and_refit(self):
        vecs = _make_clustered_vectors(600, dim=384, n_clusters=10, seed=202)
        idx = IncrementalPDXIndex(dim=384, head_dim=64)
        idx.fit(
            vecs[:400],
            chunk_ids=np.arange(1, 401),
            chat_ids=[f"c_{i % 20}" for i in range(400)],
            workspaces=["alpha" if i % 2 == 0 else "beta" for i in range(400)],
            db_rev=1,
        )
        self.assertFalse(idx.needs_refit())

        # Incremental add_batch
        added = idx.add_batch(
            vecs[400:600],
            chunk_ids=np.arange(401, 601),
            chat_ids=[f"c_new_{i}" for i in range(200)],
            workspaces=["gamma" for _ in range(200)],
            db_rev=2,
        )
        self.assertEqual(added, 200)
        self.assertEqual(idx.active_count, 600)
        self.assertEqual(idx.db_rev, 2)
        self.assertEqual(idx.max_chunk_id, 600)

        # Workspace filter must return only gamma chunks
        ids_g, chats_g, _sc_g, bg_g = idx.search(vecs[450], top_k=10, workspace="gamma", return_bg_sample=True)
        self.assertTrue(len(ids_g) > 0)
        self.assertTrue(all(int(x) >= 401 for x in ids_g.tolist()))
        self.assertTrue(all(c.startswith("c_new_") for c in chats_g))
        self.assertEqual(len(bg_g), 200)

        # Tombstone delete_ids
        top_before = int(ids_g[0])
        removed = idx.delete_ids([top_before])
        self.assertEqual(removed, 1)
        self.assertEqual(idx.active_count, 599)
        ids_after, _, _, _ = idx.search(vecs[450], top_k=10, workspace="gamma", return_bg_sample=False)
        self.assertNotIn(top_before, ids_after.tolist())

        # Tombstone ratio > 0.15 triggers needs_refit()
        idx.delete_ids(range(1, 120))
        self.assertTrue(idx.needs_refit())

    def test_save_load_pdx2_sidecar(self):
        vecs = _make_clustered_vectors(500, dim=384, n_clusters=8, seed=303)
        idx = IncrementalPDXIndex(dim=384, head_dim=64)
        idx.fit(
            vecs,
            chunk_ids=np.arange(100, 600),
            chat_ids=[f"chat_{i % 25}" for i in range(500)],
            workspaces=["work" if i % 3 == 0 else "default" for i in range(500)],
            db_rev=99,
        )
        idx.delete_ids([100, 101, 102])

        with tempfile.TemporaryDirectory() as tmp:
            sidecar = Path(tmp) / "chunks.pdx2"
            idx.save(sidecar)
            loaded = IncrementalPDXIndex.load(sidecar)

            self.assertEqual(loaded.db_rev, 99)
            self.assertEqual(loaded.max_chunk_id, 599)
            self.assertEqual(loaded.active_count, 497)
            self.assertEqual(loaded.n_deleted, 3)

            q = vecs[42]
            c1, ch1, s1, b1 = idx.search(q, top_k=15, workspace="work")
            c2, ch2, s2, b2 = loaded.search(q, top_k=15, workspace="work")
            np.testing.assert_array_equal(c1, c2)
            self.assertEqual(ch1, ch2)
            np.testing.assert_allclose(s1, s2, atol=1e-6)
            np.testing.assert_allclose(b1, b2, atol=1e-6)

    def test_coarse_chunk_tree_49(self):
        n = 1200
        vecs = _make_clustered_vectors(n, dim=384, n_clusters=16, seed=404)
        abtt_mean = vecs.mean(axis=0).astype(np.float32)
        vc = vecs - abtt_mean
        vu = vc / (np.linalg.norm(vc, axis=1, keepdims=True) + 1e-12)
        max_abs = np.max(np.abs(vu), axis=1).astype(np.float32)
        scales = np.where(max_abs > 1e-12, max_abs / 127.0, 1.0 / 127.0).astype(np.float32)
        mat_i8 = np.clip(np.rint(vu / scales[:, None]), -127, 127).astype(np.int8)

        tree = CoarseChunkTree49(dim=384)
        tree.fit(
            mat_i8[:1000],
            scales[:1000],
            chunk_ids=np.arange(1, 1001),
            chat_ids=[f"tchat_{i % 40}" for i in range(1000)],
            abtt_mean=abtt_mean,
        )
        self.assertTrue(tree.is_fitted)
        self.assertEqual(tree.size, 1000)

        # Incremental add_batch
        tree.add_batch(
            mat_i8[1000:],
            scales[1000:],
            chunk_ids=np.arange(1001, 1201),
            chat_ids=[f"tchat_{i % 40}" for i in range(1000, 1200)],
        )
        self.assertEqual(tree.size, 1200)

        # Probe search recall on exact query vectors
        hits = 0
        for qi in [5, 250, 500, 1050, 1180]:
            cids, _chats, scores, bg = tree.search(vu[qi], top_k=10, probe_cells=8)
            self.assertGreater(len(bg), 0)
            if (qi + 1) in cids.tolist():
                hits += 1
        self.assertGreaterEqual(hits, 4)

        # Save / load roundtrip
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "tree49.npz"
            tree.save(p)
            loaded = CoarseChunkTree49.load(p)
            self.assertEqual(loaded.size, 1200)
            c1, ch1, s1, _ = tree.search(vu[500], top_k=10, probe_cells=6)
            c2, ch2, s2, _ = loaded.search(vu[500], top_k=10, probe_cells=6)
            np.testing.assert_array_equal(c1, c2)
            self.assertEqual(ch1, ch2)
            np.testing.assert_allclose(s1, s2, atol=1e-6)

    def test_search_engine_and_fusion_with_pdx_and_388b_blobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "test_v23.db")
            db.init_db(db_path)
            con = db.connect(db_path)
            try:
                # Add optional omega_tier column to test tier-aware temporal decay
                con.execute("ALTER TABLE chats ADD COLUMN omega_tier TEXT")

                vecs = _make_clustered_vectors(20, dim=384, n_clusters=5, seed=505)
                rows_spec = [
                    ("chat_pdx_hot", "Quantum Photonic Compiler", "2026-12-10T10:00:00Z", "0", encode_i8s_blob(vecs[0], False)),
                    ("chat_pdx_core", "Quantum Photonic Compiler Archive", "2026-08-01T10:00:00Z", "core", encode_i8s_blob(vecs[1], True)),
                    ("chat_other_a", "Gardening Soil pH Notes", "2026-12-09T10:00:00Z", "0", encode_i8s_blob(vecs[2], False)),
                    ("chat_other_b", "Sourdough Starter Hydration", "2026-12-08T10:00:00Z", "1", encode_i8s_blob(vecs[3], False)),
                    ("chat_other_c", "Rust Async Runtime Patterns", "2026-12-07T10:00:00Z", "2", encode_i8s_blob(vecs[4], False)),
                ]
                chunk_ids = []
                chat_ids = []
                chunk_vecs = []
                for idx_i, (cid, title, ts, tier, blob) in enumerate(rows_spec):
                    con.execute(
                        "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace, url, emb, omega_tier) "
                        "VALUES (?, 'gemini', ?, ?, ?, 2, 'default', ?, ?, ?)",
                        (cid, title, ts, ts, f"https://example.com/{cid}", blob, tier),
                    )
                    txt = f"user: Discussing {title} in detail with benchmarks and architecture."
                    cur = con.execute(
                        "INSERT INTO chunks (chat_id, idx, text, emb) VALUES (?, 0, ?, ?)",
                        (cid, txt, blob),
                    )
                    rid = cur.lastrowid
                    con.execute("INSERT INTO chunks_fts(rowid, text, chat_id) VALUES (?, ?, ?)", (rid, txt, cid))
                    chunk_ids.append(rid)
                    chat_ids.append(cid)
                    chunk_vecs.append(vecs[idx_i])
                con.commit()

                # 1. Verify _cosine_blob_similarity on 388B & 386B blobs
                q = vecs[0]
                q_norm = float(np.linalg.norm(q))
                sim_388 = _cosine_blob_similarity(q, 384, q_norm, encode_i8s_blob(q, False))
                sim_386 = _cosine_blob_similarity(q, 384, q_norm, encode_i8s_blob(q, True))
                self.assertGreater(sim_388, 0.999)
                self.assertGreater(sim_386, 0.999)

                # 2. Fit IncrementalPDXIndex
                pdx = IncrementalPDXIndex(dim=384, head_dim=64)
                pdx.fit(np.vstack(chunk_vecs), chunk_ids, chat_ids)

                # 3. ProductionSearchEngine with pdx_index
                se = ProductionSearchEngine()
                res_pdx = se.search(
                    con,
                    "Quantum Photonic Compiler",
                    mode="hybrid",
                    limit=5,
                    embed_fn=lambda _t: vecs[0],
                    pdx_index=pdx,
                )
                self.assertIsNone(res_pdx["degraded"])
                cids_found = [r["chat_id"] for r in res_pdx["results"]]
                self.assertIn("chat_pdx_hot", cids_found)

                # 4. ProductionSearchEngine with 4-tuple chunk_index (ids, mat_i8, scales_f32, abtt_mean)
                abtt_m = np.vstack(chunk_vecs).mean(axis=0).astype(np.float32)
                vc = np.vstack(chunk_vecs) - abtt_m
                vu = vc / (np.linalg.norm(vc, axis=1, keepdims=True) + 1e-12)
                sc_f32 = (np.max(np.abs(vu), axis=1) / 127.0).astype(np.float32)
                mat_i8 = np.clip(np.rint(vu / sc_f32[:, None]), -127, 127).astype(np.int8)
                res_4t = se.search(
                    con,
                    "Quantum Photonic Compiler",
                    mode="hybrid",
                    limit=5,
                    embed_fn=lambda _t: vecs[0],
                    chunk_index=(np.asarray(chunk_ids, dtype=np.int64), mat_i8, sc_f32, abtt_m),
                    emb_is_abtt_int8=True,
                )
                self.assertIsNone(res_4t["degraded"])
                self.assertIn("chat_pdx_hot", [r["chat_id"] for r in res_4t["results"]])

                # 5. FourArmFusionEngine WITH pdx_index
                fusion_pdx = FourArmFusionEngine(con, pdx_index=pdx, dense_min_sim=0.10)
                dense_hits_pdx = fusion_pdx._arm_dense(vecs[0], limit=5)
                self.assertGreater(len(dense_hits_pdx), 0)
                self.assertEqual(dense_hits_pdx[0].chat_id, "chat_pdx_hot")
                self.assertTrue(dense_hits_pdx[0].metadata.get("pdx"))

                # 6. FourArmFusionEngine WITHOUT pdx_index (vectorized 388B & 386B decoding)
                fusion_scan = FourArmFusionEngine(con, pdx_index=None, dense_min_sim=0.10)
                dense_hits_scan = fusion_scan._arm_dense(vecs[0], limit=5)
                self.assertGreater(len(dense_hits_scan), 0)
                self.assertEqual(dense_hits_scan[0].chat_id, "chat_pdx_hot")

                # 7. FourArmFusionEngine _arm_temporal with omega_tier
                temp_hits = fusion_scan._arm_temporal(limit=5, query="Quantum Photonic")
                by_id = {h.chat_id: h for h in temp_hits}
                self.assertIn("chat_pdx_core", by_id)
                self.assertEqual(by_id["chat_pdx_core"].metadata.get("omega_tier"), "core")
                # Core tier (360d half-life) decays much slower than 30d default over ~132 days
                self.assertGreater(by_id["chat_pdx_core"].raw_score, 0.70)
            finally:
                con.close()


if __name__ == "__main__":
    unittest.main()

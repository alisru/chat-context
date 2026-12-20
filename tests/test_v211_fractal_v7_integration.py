"""Integration tests for Generation 7 Fractal Vector Search, IonGates & Motion Chunker."""

from __future__ import annotations

import gc
import tempfile
import unittest
from pathlib import Path

import numpy as np

from ctx.fractal_v7 import (
    FractalV7IonGatesIndex,
    FractalV7MotionChunker,
    FractalV7PDX74SIMDIndex,
    FractalV7PDXAdapter,
    SearchBodyV7,
)


def _make_clustered_corpus(n: int = 1200, d: int = 384, n_clusters: int = 12, seed: int = 42) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    centers = rng.standard_normal((n_clusters, d)).astype(np.float32)
    centers /= np.maximum(np.linalg.norm(centers, axis=1, keepdims=True), 1e-8)
    labels = rng.integers(0, n_clusters, size=n)
    vecs = centers[labels] + 0.18 * rng.standard_normal((n, d)).astype(np.float32)
    vecs /= np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-8)
    return vecs, labels


class TestFractalV7Integration(unittest.TestCase):
    def test_pdx74_simd_index_recall_parity_and_mmap(self) -> None:
        vecs, _ = _make_clustered_corpus(n=1200, d=384, seed=7)
        chat_ids = np.arange(len(vecs), dtype=np.int32) % 64

        idx_simd = FractalV7PDX74SIMDIndex(use_c_simd=True).fit(vecs, chat_ids=chat_ids)
        self.assertAlmostEqual(idx_simd.bytes_per_vec(), 74.0, delta=0.5)

        q = vecs[17].copy()
        ids_simd, scores_simd, _ = idx_simd.search(q, top_k=10)
        self.assertEqual(len(ids_simd), 10)
        self.assertIn(17, ids_simd.tolist())

        # Save and reload via mmap — both C-SIMD and pure-NumPy fallback must match
        with tempfile.TemporaryDirectory(prefix="ctx_v7_pdx_", ignore_cleanup_errors=True) as td:
            idx_simd.save_mmap(td)
            reloaded_simd = FractalV7PDX74SIMDIndex.load_mmap(td, use_c_simd=True)
            reloaded_np = FractalV7PDX74SIMDIndex.load_mmap(td, use_c_simd=False)

            ids_r, _, _ = reloaded_simd.search(q, top_k=10)
            ids_np, _, _ = reloaded_np.search(q, top_k=10)
            self.assertEqual(ids_simd.tolist(), ids_r.tolist())
            self.assertEqual(ids_r.tolist(), ids_np.tolist())
            del reloaded_simd, reloaded_np
            gc.collect()

    def test_iongates_body_and_tombstone_live_delete(self) -> None:
        vecs, _ = _make_clustered_corpus(n=1000, d=384, seed=11)
        chat_ids = np.arange(len(vecs), dtype=np.int32) % 64
        codec = FractalV7IonGatesIndex().fit(vecs, chat_ids=chat_ids)
        body = SearchBodyV7().mount_codec("iongates_int8", codec, set_default=True)
        if hasattr(body.tombstone_gate, 'bind_corpus_size'): body.tombstone_gate.bind_corpus_size(len(vecs))

        q = vecs[42].copy()
        ids_before, _, _ = body.search(q, top_k=10)
        self.assertIn(42, ids_before.tolist())

        # Live delete top-3 matches via TombstoneGate -> zero stale leaks
        to_delete = ids_before[:3].tolist()
        deleted = body.delete_ids(to_delete)
        self.assertEqual(deleted, 3)

        ids_after, _, _ = body.search(q, top_k=10)
        self.assertEqual(len(ids_after), 10)
        for dead in to_delete:
            self.assertNotIn(dead, ids_after.tolist())

    def test_motion_chunker_detects_topic_transitions(self) -> None:
        rng = np.random.default_rng(19)
        d = 64
        t1 = rng.standard_normal(d).astype(np.float32)
        t2 = rng.standard_normal(d).astype(np.float32)
        t3 = rng.standard_normal(d).astype(np.float32)
        for t in (t1, t2, t3):
            t /= np.linalg.norm(t)

        seq = []
        for topic in (t1, t2, t3):
            for _ in range(8):
                v = topic + 0.05 * rng.standard_normal(d).astype(np.float32)
                v /= np.linalg.norm(v)
                seq.append(v)
        seq_arr = np.vstack(seq).astype(np.float32)

        chunker = FractalV7MotionChunker()
        spans = chunker.chunk(seq_arr)
        self.assertGreaterEqual(len(spans), 2)
        self.assertEqual(spans[0][0], 0)
        self.assertEqual(spans[-1][1], len(seq_arr))

    def test_pdx_adapter_dropin_search_workspace_delete_and_mmap(self) -> None:
        vecs, _ = _make_clustered_corpus(n=1000, d=384, seed=23)
        chunk_ids = [10000 + i for i in range(len(vecs))]
        chat_ids = [f"chat_{i % 20}" for i in range(len(vecs))]
        workspaces = ["alpha" if i % 2 == 0 else "beta" for i in range(len(vecs))]

        adapter = FractalV7PDXAdapter(tier="pdx74_simd", use_c_simd=True).fit(
            vecs, chunk_ids=chunk_ids, chat_ids=chat_ids, workspaces=workspaces
        )
        self.assertTrue(adapter.is_fitted)
        self.assertEqual(adapter.active_count, 1000)

        q = vecs[10].copy()  # even index -> workspace "alpha", chunk_id 10010
        cids, chats, scores, bg = adapter.search(q, top_k=5, workspace="alpha")
        self.assertGreater(len(cids), 0)
        self.assertIn(10010, cids.tolist())
        self.assertEqual(len(cids), len(chats))
        self.assertEqual(len(cids), len(scores))
        self.assertGreater(len(bg), 0)

        # Delete chunk_id 10010 and verify zero stale leaks + persistence across save_mmap/load_mmap
        n_del = adapter.delete_ids([10010])
        self.assertEqual(n_del, 1)
        self.assertEqual(adapter.active_count, 999)

        with tempfile.TemporaryDirectory(prefix="ctx_v7_adapter_", ignore_cleanup_errors=True) as td:
            adapter.save_mmap(td)
            reloaded = FractalV7PDXAdapter.load_mmap(td, use_c_simd=True)
            self.assertEqual(reloaded.active_count, 999)
            cids2, _, _, _ = reloaded.search(q, top_k=5, workspace="alpha")
            self.assertNotIn(10010, cids2.tolist())
            del reloaded
            gc.collect()


if __name__ == "__main__":
    unittest.main()

"""End-to-end verification of Chat Context v2.9.9 Fractal SearchBody,
74 B/v PDX, Int8 mmap parity, ProductionSearchEngine drop-in adapter,
and FractalDualityChunker (both duality_v6 and phase_bridge_v6 routes)."""

from __future__ import annotations

import gc
import tempfile
from pathlib import Path

import numpy as np

import ctx.db as ctx_db
from ctx.fractal_v6 import (
    FractalDualityChunker,
    FractalInt8Index,
    FractalPDX74Index,
    FractalPDXAdapter,
    SearchBody,
)
from ctx.pdx_index import IncrementalPDXIndex, encode_i8s_blob
from ctx.search_engine import ProductionSearchEngine


def _norm(x: np.ndarray) -> np.ndarray:
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1e-8)


def test_search_body_ion_gates_and_mmap_parity():
    rng = np.random.default_rng(42)
    n, d = 1200, 384
    centers = _norm(rng.standard_normal((12, d)).astype(np.float32))
    cids = rng.integers(0, 12, size=n)
    vecs = _norm(centers[cids] + 0.05 * rng.standard_normal((n, d)).astype(np.float32))
    chat_ids = rng.integers(0, 10, size=n, dtype=np.int32)
    q = _norm(centers[0:1] + 0.03 * rng.standard_normal((1, d)).astype(np.float32))[0]

    int8_idx = FractalInt8Index().fit(vecs, chat_ids=chat_ids)
    pdx_idx = FractalPDX74Index().fit(vecs, chat_ids=chat_ids)
    assert abs(pdx_idx.bytes_per_vec() - 74.0) < 1e-6

    body = SearchBody()
    body.mount_codec("int8", int8_idx, set_default=True)
    body.mount_codec("pdx74", pdx_idx)

    ids_i8, scores_i8, _ = body.search(q, top_k=10)
    assert len(ids_i8) == 10
    assert body.last_state is not None
    assert "voltage_tier:int8" in body.last_state.gates_fired
    assert "ligand_bloom" not in body.last_state.gates_fired

    ids_f, _, _ = body.search(q, top_k=10, allowed_chat_mask=(1 << 0), tier="pdx74")
    assert len(ids_f) == 10
    assert "ligand_bloom" in body.last_state.gates_fired
    assert "voltage_tier:pdx74" in body.last_state.gates_fired
    assert all(int(chat_ids[i]) == 0 for i in ids_f.tolist())

    tel = body.telemetry()
    assert tel["queries"] == 2
    assert tel["filtered_queries"] == 1
    assert tel["tier_counts"] == {"int8": 1, "pdx74": 1}

    # Verify exact mmap round-trip parity for both tiers
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        p1 = Path(td) / "int8"
        p2 = Path(td) / "pdx74"
        int8_idx.save_mmap(p1)
        pdx_idx.save_mmap(p2)

        m_i8 = FractalInt8Index.load_mmap(p1)
        m_pdx = FractalPDX74Index.load_mmap(p2)

        m_ids_i8, m_scores_i8, _ = m_i8.search(q, top_k=10)
        assert np.array_equal(ids_i8, m_ids_i8)
        assert float(np.max(np.abs(scores_i8 - m_scores_i8))) < 1e-6

        ids_p, scores_p, _ = pdx_idx.search(q, top_k=10)
        m_ids_p, m_scores_p, _ = m_pdx.search(q, top_k=10)
        assert np.array_equal(ids_p, m_ids_p)
        assert float(np.max(np.abs(scores_p - m_scores_p))) < 1e-6
        del m_i8, m_pdx
        gc.collect()


def test_dropin_production_search_engine_parity_and_workspace_isolation():
    rng = np.random.default_rng(2026)
    dim = 384
    n_topics = 8
    centers = _norm(rng.standard_normal((n_topics, dim)).astype(np.float32))
    workspaces = ["work", "research"]

    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / "test_v299.sqlite"
        ctx_db.init_db(db_path)
        con = ctx_db.connect(db_path)

        all_vecs, all_cids, all_chats, all_ws = [], [], [], []
        queries = {}
        for c_idx in range(32):
            t_id = c_idx % n_topics
            ws = workspaces[c_idx % len(workspaces)]
            chat_id = f"chat_{c_idx:03d}"
            ts = "2026-12-14T10:00:00Z"
            c_vec = _norm(centers[t_id : t_id + 1] + 0.04 * rng.standard_normal((1, dim)).astype(np.float32))[0]
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url, workspace, emb) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (chat_id, "gemini", f"Topic {t_id} ({ws})", ts, ts, 3, f"https://example.local/{chat_id}", ws, encode_i8s_blob(c_vec)),
            )
            for m_idx in range(3):
                txt = f"topic_{t_id} {ws} fractal search chunk {m_idx} {chat_id}"
                con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)", (chat_id, m_idx, "user", ts, txt))
                v = _norm(centers[t_id : t_id + 1] + 0.05 * rng.standard_normal((1, dim)).astype(np.float32))[0]
                cur = con.execute("INSERT INTO chunks (chat_id, idx, text, emb) VALUES (?, ?, ?, ?)", (chat_id, m_idx, txt, encode_i8s_blob(v)))
                cid = int(cur.lastrowid)
                con.execute("INSERT INTO chunks_fts(rowid, text, chat_id) VALUES (?, ?, ?)", (cid, txt, chat_id))
                all_vecs.append(v)
                all_cids.append(cid)
                all_chats.append(chat_id)
                all_ws.append(ws)
            if t_id not in queries:
                qv = _norm(centers[t_id : t_id + 1] + 0.03 * rng.standard_normal((1, dim)).astype(np.float32))[0]
                queries[t_id] = (qv, f"topic_{t_id} fractal search", ws)
        con.commit()

        mat = np.vstack(all_vecs)
        base_pdx = IncrementalPDXIndex(dim=dim, head_dim=64)
        base_pdx.fit(mat, all_cids, all_chats, workspaces=all_ws)

        i8_adapter = FractalPDXAdapter(tier="int8", dim=dim).fit(mat, all_cids, all_chats, workspaces=all_ws)
        p74_adapter = FractalPDXAdapter(tier="pdx74", dim=dim).fit(mat, all_cids, all_chats, workspaces=all_ws)

        engine = ProductionSearchEngine()
        for t_id, (qv, qtxt, ws) in queries.items():
            efn = lambda _t, v=qv: v  # noqa: E731
            r_base = engine.search(con, qtxt, limit=5, embed_fn=efn, pdx_index=base_pdx)
            r_i8 = engine.search(con, qtxt, limit=5, embed_fn=efn, pdx_index=i8_adapter)
            r_p74 = engine.search(con, qtxt, limit=5, embed_fn=efn, pdx_index=p74_adapter)

            b_set = {r["chat_id"] for r in r_base["results"][:5]}
            assert len(b_set & {r["chat_id"] for r in r_i8["results"][:5]}) >= 4
            assert len(b_set & {r["chat_id"] for r in r_p74["results"][:5]}) >= 4

            r_ws_i8 = engine.search(con, qtxt, limit=5, workspace=ws, embed_fn=efn, pdx_index=i8_adapter)
            r_ws_p74 = engine.search(con, qtxt, limit=5, workspace=ws, embed_fn=efn, pdx_index=p74_adapter)
            assert r_ws_i8["results"] and all(r.get("workspace") == ws for r in r_ws_i8["results"])
            assert r_ws_p74["results"] and all(r.get("workspace") == ws for r in r_ws_p74["results"])

        con.close()


def test_fractal_duality_chunker_both_routes():
    rng = np.random.default_rng(7)
    topics = _norm(rng.standard_normal((5, 384)).astype(np.float32))
    seq = []
    for blk_t in [0, 1, 2, 0, 3]:
        for _ in range(6):
            seq.append(topics[blk_t] + 0.04 * rng.standard_normal(384).astype(np.float32))
    arr = _norm(np.vstack(seq).astype(np.float32))

    # Default duality_v6 route
    ch1 = FractalDualityChunker()
    spans1, threads1 = ch1.chunk_with_threads(arr)
    assert ch1.last_route == "duality_v6"
    assert spans1 == [(0, 6), (6, 12), (12, 18), (18, 24), (24, 30)]
    assert threads1[0] == threads1[3] and threads1[0] != threads1[1]

    # High-drift phase_bridge_v6 route
    ch2 = FractalDualityChunker(drift_ratio_threshold=0.0, long_seq_threshold=1)
    spans2, threads2 = ch2.chunk_with_threads(arr)
    assert ch2.last_route == "phase_bridge_v6"
    assert spans2 == [(0, 6), (6, 12), (12, 18), (18, 24), (24, 30)]
    assert threads2[0] == threads2[3] and threads2[0] != threads2[1]


import unittest




def test_mcp_context_window_circuit_breakers():
    from ctx.mcp_server import _call_tool

    orig_db_path = ctx_db.DB_PATH
    try:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "cb_test.sqlite"
            ctx_db.DB_PATH = db_path
            ctx_db.init_db(db_path)
            con = ctx_db.connect(db_path)
            ts = "2026-12-14T12:00:00Z"
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, url, workspace) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("mega_chat", "gemini", "Mega Chat", ts, ts, 10, "https://example.local/mega", "default"),
            )
            big_turn = "A" * 15000
            for i in range(10):
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                    ("mega_chat", i, "assistant", ts, f"turn_{i} " + big_turn),
                )
            big_canvas = "B" * 90000
            con.execute(
                "INSERT INTO canvases (id, chat_id, title, type, updated, content) VALUES (?, ?, ?, ?, ?, ?)",
                ("mega_cv", "mega_chat", "Huge HTML Canvas", "html", ts, big_canvas),
            )
            con.commit()
            con.close()

            # 1. get_canvas must cap at 16k default and paginate cleanly
            c1 = _call_tool("get_canvas", {"canvas_id": "mega_cv"})
            assert c1["truncated"] is True
            assert c1["total_chars"] == 90000
            assert c1["next_offset"] == 16000
            assert len(c1["content"]) < 17000

            c2 = _call_tool("get_canvas", {"canvas_id": "mega_cv", "offset": 80000})
            assert c2["truncated"] is False
            assert c2["next_offset"] is None
            assert len(c2["content"]) == 10000

            # 2. get_chat must cap total chars (16k default) instead of dumping all 150k chars
            g1 = _call_tool("get_chat", {"chat_id": "mega_chat"})
            assert g1["truncated"] is True
            assert g1["returned"] == 1
            assert g1["next_offset"] == 1
            assert g1["chars_returned"] <= 16000

            # 3. get_chats_bulk inline must cap total chars (48k default) and return hint
            b1 = _call_tool("get_chats_bulk", {"chat_ids": ["mega_chat"]})
            assert b1["mode"] == "inline"
            assert b1["truncated"] is True
            assert b1["chars_returned"] <= 48000
            assert "out_path" in b1.get("hint", "")
    finally:
        ctx_db.DB_PATH = orig_db_path


class TestV299FractalSearchV6(unittest.TestCase):
    def test_ion_gates_and_mmap_parity(self):
        test_search_body_ion_gates_and_mmap_parity()

    def test_production_search_engine_parity(self):
        test_dropin_production_search_engine_parity_and_workspace_isolation()

    def test_duality_chunker_routes(self):
        test_fractal_duality_chunker_both_routes()

    def test_mcp_circuit_breakers(self):
        test_mcp_context_window_circuit_breakers()

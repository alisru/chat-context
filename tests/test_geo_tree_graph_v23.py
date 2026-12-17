"""Comprehensive v2.3.0 unit & SQLite integration tests for:
- Expanding777Tree (ctx/geo_tree.py) + topics.build_topic_tree / assign_chat_to_tree
- ImprovedGapJumpingGraph / PCEC-Givens (ctx/geo_graph.py)
- SerendipityEngine precomputed bridge fast path & fallback (ctx/notebook_capsule.py)
- topic_matcher multi-codec blob decoding & shortcut boost (ctx/topic_matcher.py)
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ctx.db import connect, init_db
from ctx.geo_graph import ImprovedGapJumpingGraph, get_bridges, get_shortcuts_for_chat
from ctx.geo_tree import Expanding777Tree, get_hierarchy_json
from ctx.notebook_capsule import SerendipityEngine
from ctx.topic_matcher import _decode_emb_blob, find_related_chats_sqlite, _ABTT_CACHE
from ctx.topics import assign_chat_to_tree, build_topic_tree


def _unit(v: np.ndarray) -> np.ndarray:
    v = np.asarray(v, dtype=np.float32)
    return v / max(float(np.linalg.norm(v)), 1e-9)


def _make_clustered_vectors(
    n_clusters: int,
    per_cluster: int,
    dim: int = 64,
    noise: float = 0.08,
    seed: int = 123,
) -> tuple[np.ndarray, list[str], list[int]]:
    rng = np.random.default_rng(seed)
    centers = []
    for _ in range(n_clusters):
        c = rng.normal(0.0, 1.0, dim).astype(np.float32)
        centers.append(_unit(c))
    vecs = []
    ids = []
    islands = []
    for c_idx, c in enumerate(centers):
        for j in range(per_cluster):
            v = _unit(c + rng.normal(0.0, noise, dim).astype(np.float32))
            vecs.append(v)
            ids.append(f"c{c_idx}_{j:03d}")
            islands.append(c_idx)
    return np.vstack(vecs).astype(np.float32), ids, islands


class TestExpanding777Tree(unittest.TestCase):
    def test_fit_bulk_adaptive_branching_and_early_stop(self):
        # 1) Tight homogeneous cluster (mean cos >> 0.88) should stop early as a single leaf
        rng = np.random.default_rng(7)
        base = _unit(rng.normal(0.0, 1.0, 64))
        tight_vecs = np.vstack([_unit(base + rng.normal(0.0, 0.01, 64)) for _ in range(40)])
        tight_ids = [f"t_{i}" for i in range(40)]

        tight_tree = Expanding777Tree()
        tight_tree.fit_bulk(tight_vecs, tight_ids, max_leaf_size=20, min_split_size=8, max_depth=3, stop_intra_cos=0.88)
        self.assertTrue(tight_tree.nodes["root"].is_leaf)
        self.assertEqual(len(tight_tree.nodes), 1)

        # 2) 3 distinct clusters of 24 items each (72 total): should branch adaptively, not exceed 7
        vecs, ids, _ = _make_clustered_vectors(n_clusters=3, per_cluster=24, dim=64, noise=0.05, seed=11)
        tree = Expanding777Tree()
        tree.fit_bulk(vecs, ids, max_leaf_size=28, min_split_size=8, max_depth=3, stop_intra_cos=0.88)
        self.assertFalse(tree.nodes["root"].is_leaf)
        self.assertGreaterEqual(len(tree.nodes["root"].child_ids), 2)
        self.assertLessEqual(len(tree.nodes["root"].child_ids), 7)
        self.assertEqual(len(tree.membership), len(ids))
        for nid, node in tree.nodes.items():
            self.assertLessEqual(node.depth, 3)

    def test_add_incremental_split_and_drift_rebalance(self):
        # Build small 2-cluster tree where each leaf has 6 items, max_leaf_size=8
        vecs, ids, _ = _make_clustered_vectors(n_clusters=2, per_cluster=10, dim=32, noise=0.04, seed=21)
        tree = Expanding777Tree()
        tree.fit_bulk(vecs, ids, max_leaf_size=12, min_split_size=4, max_depth=3, stop_intra_cos=0.995)
        self.assertFalse(tree.nodes["root"].is_leaf)

        # Push 10 new items into cluster 0 with a shifted direction to trigger leaf split and/or drift rebalance
        rng = np.random.default_rng(99)
        target_leaf_id = tree.membership[ids[0]]
        orig_center = tree.nodes[target_leaf_id].center.copy()
        ortho = rng.normal(0.0, 1.0, 32).astype(np.float32)
        ortho -= float(np.dot(ortho, orig_center)) * orig_center
        ortho = _unit(ortho)

        for k in range(10):
            # Gradually drift away from orig_center while still routing to same branch initially
            alpha = 0.25 + 0.05 * k
            v = _unit((1.0 - alpha) * orig_center + alpha * ortho)
            leaf_assigned = tree.add_incremental(v, f"inc_{k}")
            self.assertIn(leaf_assigned, tree.nodes)

        self.assertEqual(len(tree.membership), len(ids) + 10)
        # Verify depth-2 children were created via leaf split or rebalance
        max_seen_depth = max(n.depth for n in tree.nodes.values())
        self.assertGreaterEqual(max_seen_depth, 2)

    def test_sqlite_roundtrip_and_hierarchy_json(self):
        vecs, ids, _ = _make_clustered_vectors(n_clusters=4, per_cluster=18, dim=48, noise=0.06, seed=31)
        tree = Expanding777Tree()
        tree.fit_bulk(vecs, ids, max_leaf_size=15, min_split_size=6, max_depth=3, stop_intra_cos=0.98)
        for nid, node in tree.nodes.items():
            node.label = f"Topic {nid}"

        con = sqlite3.connect(":memory:")
        tree.save_to_sqlite(con)

        loaded = Expanding777Tree.load_from_sqlite(con)
        self.assertEqual(set(loaded.nodes.keys()), set(tree.nodes.keys()))
        self.assertEqual(loaded.membership, tree.membership)
        for nid, node in tree.nodes.items():
            lnode = loaded.nodes[nid]
            self.assertEqual(lnode.label, node.label)
            self.assertEqual(lnode.item_count, node.item_count)
            self.assertEqual(lnode.is_leaf, node.is_leaf)
            np.testing.assert_allclose(lnode.center, node.center, atol=1e-5)

        # Verify depth1_id / depth2_id populated in topic_tree_membership
        d1_count = con.execute("SELECT COUNT(*) FROM topic_tree_membership WHERE depth1_id IS NOT NULL").fetchone()[0]
        self.assertEqual(d1_count, len(ids))

        # Verify hierarchy JSON structure
        h = get_hierarchy_json(con)
        self.assertEqual(h["node_id"], "root")
        self.assertEqual(h["depth"], 0)
        self.assertGreaterEqual(len(h["children"]), 2)
        total_child_items = sum(ch["item_count"] for ch in h["children"])
        self.assertEqual(total_child_items, len(ids))

        # Incremental insert after reload works cleanly
        new_leaf = loaded.add_incremental(vecs[0], "post_reload_item")
        self.assertIn(new_leaf, loaded.nodes)
        con.close()

    def test_topics_build_and_assign_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "tree_topics.sqlite"
            init_db(db_path)
            con = connect(db_path)

            vecs, ids, islands = _make_clustered_vectors(n_clusters=3, per_cluster=10, dim=384, noise=0.05, seed=41)
            titles = [
                ("Quantum Lattice Dynamics", "Exploring lattice gauge theory and quantum entanglement"),
                ("Sourdough Fermentation Guide", "Hydration ratios, wild yeast starters, and hearth baking"),
                ("Rust Async Runtime Internals", "Work-stealing executors, epoll reactors, and futures"),
            ]
            for cid, vec, isl in zip(ids, vecs, islands):
                t, body = titles[isl]
                con.execute(
                    "INSERT INTO chats(id, source, title, started, updated, n_msgs, emb) VALUES(?,?,?,?,?,?,?)",
                    (cid, "gemini", f"{t} {cid}", "2026-12-01", "2026-12-10", 4, vec.astype(np.float32).tobytes()),
                )
                con.execute(
                    "INSERT INTO chunks(chat_id, idx, text, emb) VALUES(?,?,?,?)",
                    (cid, 0, body, vec.astype(np.float32).tobytes()),
                )
            con.commit()

            res = build_topic_tree(con, max_leaf_size=12, min_split_size=5, max_depth=3, stop_intra_cos=0.95)
            self.assertEqual(res["chats"], len(ids))
            self.assertGreater(res["nodes"], 1)
            self.assertEqual(res["hierarchy"]["node_id"], "root")
            # Depth-1 nodes should have non-empty human-readable labels
            for child in res["hierarchy"]["children"]:
                self.assertTrue(len(child["label"]) > 0)

            # Incremental assignment via assign_chat_to_tree
            assigned = assign_chat_to_tree(con, "new_chat_999", vecs[0])
            self.assertIsNotNone(assigned)
            row = con.execute(
                "SELECT leaf_node_id, depth1_id FROM topic_tree_membership WHERE chat_id='new_chat_999'"
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], assigned)
            con.close()


class TestImprovedGapJumpingGraph(unittest.TestCase):
    def test_exact_blas_knn_and_cross_island_bridges(self):
        # Create 3 islands with controlled mid-band cross-island overlap (~0.50 cosine)
        rng = np.random.default_rng(101)
        dim = 64
        shared_axis = _unit(rng.normal(0.0, 1.0, dim))
        island_axes = []
        for _ in range(3):
            a = rng.normal(0.0, 1.0, dim).astype(np.float32)
            a -= float(np.dot(a, shared_axis)) * shared_axis
            island_axes.append(_unit(a))

        vecs_list = []
        chat_ids = []
        island_ids = []
        for isl in range(3):
            # Mix sqrt(0.5)*shared_axis + sqrt(0.5)*island_axis -> cross-island cos ~ 0.50 (inside 0.32..0.72)
            base = _unit(np.sqrt(0.5) * shared_axis + np.sqrt(0.5) * island_axes[isl])
            for j in range(12):
                v = _unit(base + rng.normal(0.0, 0.05, dim).astype(np.float32))
                vecs_list.append(v)
                chat_ids.append(f"isl{isl}_{j:02d}")
                island_ids.append(f"island_{isl}")

        vecs = np.vstack(vecs_list).astype(np.float32)
        g = ImprovedGapJumpingGraph()
        g.build(vecs, chat_ids, island_ids=island_ids, max_degree=24, knn_budget=16, bridge_budget=4, shortcut_budget=4, n_landmarks=10, chunk_size=10)

        # Verify exact BLAS kNN matches brute-force top-16 for node 0
        sims0 = vecs @ vecs[0]
        sims0[0] = -np.inf
        expected_top16 = {chat_ids[i] for i in np.argsort(-sims0)[:16]}
        actual_knn = set(g.edges[chat_ids[0]]["knn"].keys())
        self.assertEqual(actual_knn, expected_top16)

        # Verify cross-island bridges are in [0.32, 0.72] and strictly across different islands
        island_lookup = dict(zip(chat_ids, island_ids))
        bridge_count = 0
        for src, by_type in g.edges.items():
            self.assertLessEqual(g.degree(src), 24)
            for dst, w in by_type["bridge"].items():
                bridge_count += 1
                self.assertNotEqual(island_lookup[src], island_lookup[dst])
                self.assertGreaterEqual(w, 0.32 - 1e-5)
                self.assertLessEqual(w, 0.72 + 1e-5)
        self.assertGreater(bridge_count, 0)
        self.assertEqual(len(g.landmarks), 10)

    def test_weakest_knn_eviction_preserves_bridges_and_shortcuts(self):
        g = ImprovedGapJumpingGraph(max_degree=6, knn_budget=4, bridge_budget=2, shortcut_budget=2)
        # Add 4 knn edges with distinct weights (oldest has highest weight 0.95!)
        g.add_edge("src", "knn_strongest_oldest", 0.95, "knn")
        g.add_edge("src", "knn_weakest", 0.12, "knn")
        g.add_edge("src", "knn_mid1", 0.60, "knn")
        g.add_edge("src", "knn_mid2", 0.75, "knn")
        # Add 2 bridges and 1 shortcut -> total would be 7 > max_degree(6)
        g.add_edge("src", "br_1", 0.45, "bridge")
        g.add_edge("src", "br_2", 0.50, "bridge")
        g.add_edge("src", "sc_1", 0.80, "shortcut")

        self.assertEqual(g.degree("src"), 6)
        # Weakest knn must be evicted, NOT oldest strongest knn (fixing pop(0) bug)
        self.assertNotIn("knn_weakest", g.edges["src"]["knn"])
        self.assertIn("knn_strongest_oldest", g.edges["src"]["knn"])
        # Bridges and shortcuts must be preserved
        self.assertIn("br_1", g.edges["src"]["bridge"])
        self.assertIn("br_2", g.edges["src"]["bridge"])
        self.assertIn("sc_1", g.edges["src"]["shortcut"])

    def test_multi_bucket_spectral_coherence_gate_interleaved_and_noise(self):
        rng = np.random.default_rng(2026)
        dim = 128
        g = ImprovedGapJumpingGraph()

        # 1) Two interleaved coherent workflows on distinct landmark pairs:
        # Workflow A: (L0, L1), Workflow B: (L2, L3)
        dir_a = _unit(rng.normal(0.0, 1.0, dim))
        dir_b = _unit(rng.normal(0.0, 1.0, dim))

        fired_a = False
        fired_b = False
        for step in range(6):
            qa = _unit(dir_a + rng.normal(0.0, 0.08, dim))
            qb = _unit(dir_b + rng.normal(0.0, 0.08, dim))
            if g.record_jump("chat_a1", "chat_a2", qa, "L0", "L1", window=12, coherence_thresh=0.35):
                fired_a = True
            if g.record_jump("chat_b1", "chat_b2", qb, "L2", "L3", window=12, coherence_thresh=0.35):
                fired_b = True

        self.assertTrue(fired_a, "Workflow A coherent burst should wire shortcut")
        self.assertTrue(fired_b, "Workflow B coherent burst should wire shortcut despite interleaving")
        self.assertIn("chat_a2", g.edges["chat_a1"]["shortcut"])
        self.assertIn("chat_b2", g.edges["chat_b1"]["shortcut"])

        # 2) Pure random isotropic noise across multiple buckets -> 0 false triggers
        false_triggers = 0
        for step in range(80):
            q_noise = _unit(rng.normal(0.0, 1.0, dim))
            b_idx = step % 4
            if g.record_jump(
                f"n_src_{b_idx}",
                f"n_dst_{b_idx}",
                q_noise,
                f"NL_{b_idx}",
                f"NL_{b_idx + 10}",
                window=12,
                coherence_thresh=0.35,
            ):
                false_triggers += 1
        self.assertEqual(false_triggers, 0, "Random noise must produce 0 false shortcut triggers")

    def test_sqlite_roundtrip_and_query_helpers(self):
        g = ImprovedGapJumpingGraph()
        g.landmarks = ["c1", "c2", "c3"]
        g.add_edge("c1", "c2", 0.91, "knn")
        g.add_edge("c1", "c3", 0.52, "bridge")
        g.add_edge("c3", "c1", 0.52, "bridge")
        g.add_edge("c1", "c4", 0.83, "shortcut")
        g.add_edge("c1", "c5", 0.67, "shortcut")

        con = sqlite3.connect(":memory:")
        g.save_to_sqlite(con)

        loaded = ImprovedGapJumpingGraph.load_from_sqlite(con)
        self.assertEqual(loaded.landmarks, ["c1", "c2", "c3"])
        self.assertAlmostEqual(loaded.edges["c1"]["knn"]["c2"], 0.91, places=5)
        self.assertAlmostEqual(loaded.edges["c1"]["bridge"]["c3"], 0.52, places=5)
        self.assertAlmostEqual(loaded.edges["c1"]["shortcut"]["c4"], 0.83, places=5)

        shortcuts = get_shortcuts_for_chat(con, "c1", limit=12)
        self.assertEqual([cid for cid, _ in shortcuts], ["c4", "c5"])
        self.assertAlmostEqual(shortcuts[0][1], 0.83, places=5)

        bridges = get_bridges(con, limit=10)
        self.assertEqual(len(bridges), 1)  # deduplicated undirected pair
        self.assertAlmostEqual(bridges[0]["weight"], 0.52, places=5)
        con.close()


class TestSerendipityAndTopicMatcherV23(unittest.TestCase):
    def test_serendipity_uses_persisted_bridges_and_scoped_kg(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "serendipity.sqlite"
            init_db(db_path)
            con = connect(db_path)

            con.execute("INSERT INTO topics(id, name, user_named) VALUES (1, 'Physics', 0), (2, 'Music', 0), (3, 'Cooking', 0)")
            chats = [
                ("c_phys", "gemini", "Harmonic Oscillators and Resonance", 1, "Standing waves resonance harmonics frequency spectra"),
                ("c_music", "gemini", "Acoustic Strings and Resonance", 2, "Acoustic resonance harmonics overtone frequency strings"),
                ("c_cook", "gemini", "Thermal Diffusion in Cast Iron", 3, "Thermal conduction heat transfer skillet resonance"),
            ]
            for cid, src, title, tid, msg in chats:
                con.execute(
                    "INSERT INTO chats(id, source, title, started, updated, n_msgs, topic_id) VALUES(?,?,?,?,?,?,?)",
                    (cid, src, title, "2026-12-01", "2026-12-10", 5, tid),
                )
                con.execute("INSERT INTO messages(chat_id, idx, role, text) VALUES(?,?,?,?)", (cid, 0, "user", msg))

            # Link c_phys and c_cook in KG so they should be excluded
            con.execute("INSERT INTO kg_nodes(id, node_type, ref_id, label, created_at) VALUES (1, 'chat', 'c_phys', 'Phys', '2026-12-01')")
            con.execute("INSERT INTO kg_nodes(id, node_type, ref_id, label, created_at) VALUES (2, 'chat', 'c_cook', 'Cook', '2026-12-01')")
            con.execute("INSERT INTO kg_edges(src_id, dst_id, rel_type, base_weight, created_at) VALUES (1, 2, 'related', 1.0, '2026-12-01')")

            # Persist precomputed bridges
            g = ImprovedGapJumpingGraph()
            g.add_edge("c_phys", "c_cook", 0.50, "bridge")  # KG-linked -> must be filtered out
            g.add_edge("c_phys", "c_music", 0.48, "bridge")  # Unlinked -> must be returned!
            g.save_to_sqlite(con)

            eng = SerendipityEngine(con)
            # Guard against full-table _linked_pairs() ever being called on the bridge fast path
            def _forbid_full_scan():
                raise AssertionError("_linked_pairs() full-table scan should not be called when bridges exist!")
            eng._linked_pairs = _forbid_full_scan  # type: ignore

            hits = eng.find_creative_collisions(n=3, min_sim=0.25, max_sim=0.65)
            self.assertEqual(len(hits), 1)
            pair_ids = {hits[0]["chat_a"]["id"], hits[0]["chat_b"]["id"]}
            self.assertEqual(pair_ids, {"c_phys", "c_music"})
            self.assertIn("resonance", hits[0]["bridge_terms"])
            self.assertIn("compare how", hits[0]["collision_prompt"].lower())
            self.assertAlmostEqual(hits[0]["similarity"], 0.48, places=4)
            con.close()

    def test_serendipity_fallback_when_no_bridges(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "serendipity_fallback.sqlite"
            init_db(db_path)
            con = connect(db_path)
            con.execute("INSERT INTO topics(id, name, user_named) VALUES (1, 'Alpha', 0), (2, 'Beta', 0)")
            con.execute(
                "INSERT INTO chats(id, source, title, started, updated, n_msgs, topic_id) VALUES('a1','gemini','Graph Diffusion Alpha','2026-12-01','2026-12-10',4,1)"
            )
            con.execute(
                "INSERT INTO chats(id, source, title, started, updated, n_msgs, topic_id) VALUES('b1','gemini','Thermal Diffusion Beta','2026-12-01','2026-12-10',4,2)"
            )
            con.execute("INSERT INTO messages(chat_id, idx, role, text) VALUES('a1',0,'user','spectral graph diffusion kernel eigenvalues manifold')")
            con.execute("INSERT INTO messages(chat_id, idx, role, text) VALUES('b1',0,'user','thermal diffusion kernel conduction steel plates')")
            con.commit()

            eng = SerendipityEngine(con)
            hits = eng.find_creative_collisions(n=2, min_sim=0.10, max_sim=0.80)
            self.assertEqual(len(hits), 1)
            self.assertEqual({hits[0]["chat_a"]["id"], hits[0]["chat_b"]["id"]}, {"a1", "b1"})
            con.close()

    def test_topic_matcher_emb_decoding_and_shortcut_boost(self):
        rng = np.random.default_rng(55)
        raw = _unit(rng.normal(0.0, 1.0, 384)).astype(np.float32)

        # Verify all 5 supported blob lengths decode to 384-D float32 arrays
        b1536 = raw.tobytes()
        b768 = raw.astype(np.float16).tobytes()
        q8 = np.clip(np.rint(raw * 127.0), -127, 127).astype(np.int8)
        b384 = q8.tobytes()
        scale = float(np.max(np.abs(raw))) / 127.0
        q_sym = np.clip(np.rint(raw / np.float32(scale)), -127, 127).astype(np.int8).tobytes()
        b386 = np.array([scale], dtype="<f2").tobytes() + q_sym
        b388 = np.array([scale], dtype="<f4").tobytes() + q_sym

        for blob in (b1536, b768, b384, b386, b388):
            dec = _decode_emb_blob(blob)
            self.assertIsNotNone(dec)
            self.assertEqual(dec.shape, (384,))
            self.assertGreater(float(np.dot(_unit(dec), raw)), 0.99)

        # Verify find_related_chats_sqlite works cleanly with chat_geo_edges shortcut present
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "tm_shortcut.sqlite"
            init_db(db_path)
            con = connect(db_path)
            _ABTT_CACHE.update({"rev": None, "ids": [], "abtt": None, "mu": None, "pc1": None})

            con.execute(
                "INSERT INTO chats(id, source, title, started, updated, n_msgs, emb) VALUES(?,?,?,?,?,?,?)",
                ("q_chat", "gemini", "Graph Shortcut Query", "2026-12-01", "2026-12-10", 2, b1536),
            )
            con.execute(
                "INSERT INTO chats(id, source, title, started, updated, n_msgs, emb) VALUES(?,?,?,?,?,?,?)",
                ("sc_target", "gemini", "Graph Shortcut Target", "2026-12-01", "2026-12-10", 2, b388),
            )
            con.execute("INSERT INTO chunks(chat_id, idx, text, emb) VALUES(?,?,?,?)", ("q_chat", 0, "graph shortcut coherence gate", b1536))
            con.execute("INSERT INTO chunks(chat_id, idx, text, emb) VALUES(?,?,?,?)", ("sc_target", 0, "graph shortcut coherence gate", b388))
            for idx_d, (dcid, dblob) in enumerate([("dist_1", b768), ("dist_2", b386), ("dist_3", b384), ("dist_4", b1536)]):
                dv = _unit(rng.normal(0.0, 1.0, 384)).astype(np.float32).tobytes()
                con.execute(
                    "INSERT INTO chats(id, source, title, started, updated, n_msgs, emb) VALUES(?,?,?,?,?,?,?)",
                    (dcid, "gemini", f"Unrelated Distractor {idx_d}", "2026-12-01", "2026-12-10", 2, dv),
                )
                con.execute("INSERT INTO chunks(chat_id, idx, text, emb) VALUES(?,?,?,?)", (dcid, 0, f"completely unrelated topic {idx_d} baking garden", dblob))
            con.execute("INSERT INTO chunks_fts(rowid, text, chat_id) SELECT id, text, chat_id FROM chunks")

            g = ImprovedGapJumpingGraph()
            g.add_edge("q_chat", "sc_target", 0.85, "shortcut")
            g.save_to_sqlite(con)

            res = find_related_chats_sqlite(con, query_text="", cid="q_chat", k=5, include_weak=True)
            self.assertTrue(any(r["id"] == "sc_target" for r in res))
            con.close()


if __name__ == "__main__":
    unittest.main()

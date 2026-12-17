"""Tests for Chat Context v2.3.0:
- SBL-WY-777 Isolated Working Memory (49-room routing, 7-slot active cap, L3 archive)
- 4-Way Write Gate (save / update / flip_opposite / ignore / blocked_locked)
- Clamped 7-Tier Hybrid Symplectic Clock (monotonic, zero zombie resurrection)
- Knowledge Graph Hygiene, Aggregate-Before-Upsert, Coherence-Gated Co-Retrieval, 4-Stage Pruning
- Tier-aware FastRecall & BatonHandoff, and Room-diverse MorningRadar OpenLoopExtractor
"""

from __future__ import annotations

import sqlite3
import unittest

from ctx.baton_handoff import BatonHandoffBuilder
from ctx.db import SCHEMA, V170_GRAPH_AND_FTS_SCHEMA
from ctx.fast_recall import FastRecallService
from ctx.graph import (
    extract_entities_from_text,
    index_chat_graph,
    prune_kg_edges,
    record_co_retrieval,
    reset_co_retrieval_buffer,
)
from ctx.memory_guard import (
    OMEGA_TIERS,
    TIER_HALF_LIVES_DAYS,
    MemoryLifecycleGuard,
    PolarityAnalyzer,
    hybrid_recency,
    route_room,
)
from ctx.morning_radar import OpenLoopExtractor


def _make_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(SCHEMA)
    con.executescript(V170_GRAPH_AND_FTS_SCHEMA)
    return con


class TestKnowledgeGraphV23(unittest.TestCase):
    def setUp(self) -> None:
        reset_co_retrieval_buffer()

    def test_entity_hygiene_filters_noise(self) -> None:
        long_sym = "a" * 52
        text = (
            "Check and/or yes/no true/false read/write input/output on/off up/down in/out "
            "dated 2026/12/11 or 12/31 ratio 3/4. "
            f"Ignore `has space` and `{long_sym}` but keep `valid_symbol`, "
            "keep snake_case_key, module:item, and Q3.2.1 and [[Design Doc]]."
        )
        ents = extract_entities_from_text(text)
        refs = {(e["node_type"], e["ref_id"]) for e in ents}

        for stop in ("and/or", "yes/no", "true/false", "read/write", "input/output", "on/off", "up/down", "in/out"):
            self.assertNotIn(("entity_key", stop), refs)
        self.assertNotIn(("entity_key", "2026/12/11"), refs)
        self.assertNotIn(("entity_key", "12/31"), refs)
        self.assertNotIn(("entity_key", "3/4"), refs)
        self.assertNotIn(("symbol", "has space"), refs)
        self.assertNotIn(("symbol", long_sym), refs)

        self.assertIn(("symbol", "valid_symbol"), refs)
        self.assertIn(("entity_key", "snake_case_key"), refs)
        self.assertIn(("entity_key", "module:item"), refs)
        self.assertIn(("coord", "Q3.2.1"), refs)
        self.assertIn(("wikilink", "design doc"), refs)

    def test_index_chat_graph_aggregate_before_upsert(self) -> None:
        con = _make_db()
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs) VALUES (?, ?, ?, ?, ?, ?)",
            ("chat_agg", "claude", "Aggregate Test", "2026-12-01T10:00:00Z", "2026-12-01T11:00:00Z", 5),
        )
        # 25 distinct entities across multiple chunks with different timestamps; top 16 should survive
        chunks = []
        for msg_i in range(5):
            # Repeat alpha_entity and beta_entity in every chunk so they rank highest
            terms = ["alpha_entity", "beta_entity"] + [f"rare_term_{msg_i}_{j}" for j in range(5)]
            chunks.append(
                {
                    "idx": msg_i,
                    "created_at": f"2026-12-01T10:0{msg_i}:00Z",
                    "text": " ".join(terms),
                }
            )
        index_chat_graph(con, "chat_agg", chunks, [])

        edges = con.execute(
            "SELECT e.valid_from, e.base_weight, n.ref_id "
            "FROM kg_edges e JOIN kg_nodes n ON n.id = e.dst_id "
            "WHERE e.rel_type = 'mentions'"
        ).fetchall()

        self.assertEqual(len(edges), 16)
        # Every edge must use stable chat_started_iso, never per-message timestamps
        self.assertTrue(all(vf == "2026-12-01T10:00:00Z" for vf, _, _ in edges))
        weights_by_ref = {ref: w for _, w, ref in edges}
        self.assertAlmostEqual(weights_by_ref["alpha_entity"], 1.5, places=4)
        self.assertAlmostEqual(weights_by_ref["beta_entity"], 1.5, places=4)

    def test_coherence_gated_co_retrieval(self) -> None:
        con = _make_db()
        now = "2026-12-11T00:00:00Z"
        for i in range(1, 10):
            con.execute(
                "INSERT INTO kg_nodes (id, node_type, ref_id, label, created_at) VALUES (?, 'entity_key', ?, ?, ?)",
                (i, f"ent_{i}", f"ent_{i}", now),
            )
        con.commit()

        # One-off noise retrieval must NOT persist a co_retrieved edge
        record_co_retrieval(con, 1, [2], score=1.0)
        cnt = con.execute("SELECT COUNT(*) FROM kg_edges WHERE rel_type = 'co_retrieved'").fetchone()[0]
        self.assertEqual(cnt, 0)

        # Dilute buffer with unrelated targets so a 2nd hit is below coherence threshold
        for other in (3, 4, 5, 6, 7, 8):
            record_co_retrieval(con, 1, [other], score=0.5)
        record_co_retrieval(con, 1, [2], score=0.5)
        cnt = con.execute("SELECT COUNT(*) FROM kg_edges WHERE rel_type = 'co_retrieved'").fetchone()[0]
        self.assertEqual(cnt, 0)

        # 3rd co-retrieval crosses count >= 3 gate and persists a SINGLE folded edge
        record_co_retrieval(con, 1, [2], score=1.0)
        record_co_retrieval(con, 1, [2], score=1.0)
        rows = con.execute(
            "SELECT src_id, dst_id, rel_type, co_retrieval_count, hebbian_weight "
            "FROM kg_edges WHERE src_id = 1 AND dst_id = 2 AND rel_type = 'co_retrieved'"
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertGreaterEqual(rows[0][3], 3)
        self.assertGreater(rows[0][4], 0.15)

    def test_prune_kg_edges_folding_stophubs_degree_and_quiet_room(self) -> None:
        con = _make_db()
        now = "2026-12-11T00:00:00Z"

        # Create 25 chats: 22 in noisy room 1 (topic_id=1), 3 in quiet room 7 (topic_id=7)
        chat_nids: dict[str, int] = {}
        for i in range(25):
            cid = f"chat_{i}"
            tid = 1 if i < 22 else 7
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, topic_id) VALUES (?, 'claude', ?, ?, ?, 4, ?)",
                (cid, f"Chat {i}", now, now, tid),
            )
            cur = con.execute(
                "INSERT INTO kg_nodes (node_type, ref_id, label, created_at) VALUES ('chat', ?, ?, ?)",
                (cid, cid, now),
            )
            chat_nids[cid] = int(cur.lastrowid)

        def add_ent(ref: str) -> int:
            cur = con.execute(
                "INSERT INTO kg_nodes (node_type, ref_id, label, created_at) VALUES ('entity_key', ?, ?, ?)",
                (ref, ref, now),
            )
            return int(cur.lastrowid)

        # 1. Stop-hub entity connected to 10 chats (df=10 > 0.15 * 25 = 3.75) with duplicate timestamps
        hub_id = add_ent("generic_hub")
        for i in range(10):
            for t in range(4):
                con.execute(
                    "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at, last_fired_at) "
                    "VALUES (?, ?, 'mentions', 1.0, ?, ?, ?)",
                    (chat_nids[f"chat_{i}"], hub_id, f"2026-12-01T00:0{t}:00Z", now, f"2026-12-02T00:0{t}:00Z"),
                )

        # 2. Single-mention noise entities (df == 1, base_weight == 1.0)
        for i in range(60):
            nid = add_ent(f"noise_ent_{i}")
            con.execute(
                "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at) "
                "VALUES (?, ?, 'mentions', 1.0, '2026-12-01T00:00:00Z', ?)",
                (chat_nids[f"chat_{i % 20}"], nid, now),
            )

        # 3. Legitimate shared entity with > max_deg_ent edges when max_deg_ent=6:
        #    Connected to 10 noisy-room chats (high weight) + 3 quiet-room chats (lower weight)
        #    Use n_chats=25 and max_df_ratio=0.60 so shared_ent isn't treated as a stop-hub in this check,
        #    OR test quiet-room preservation directly with max_df_ratio=0.60 and separately test stop-hubs.
        #    Here: hub_id has df=10/25=0.40; let's connect shared_ent to 3 noisy chats + 2 quiet chats?
        #    Better: create 50 chats total! Then df=6 for shared_ent is 12% < 15%, while hub_id df=15 is 30% > 15%!
        for i in range(25, 50):
            cid = f"chat_{i}"
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, topic_id) VALUES (?, 'claude', ?, ?, ?, 4, 2)",
                (cid, f"Chat {i}", now, now),
            )
            cur = con.execute(
                "INSERT INTO kg_nodes (node_type, ref_id, label, created_at) VALUES ('chat', ?, ?, ?)",
                (cid, cid, now),
            )
            chat_nids[cid] = int(cur.lastrowid)

        # Add 5 more chats to hub_id so df=15 > 0.15 * 50 = 7.5
        for i in range(10, 15):
            con.execute(
                "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at) "
                "VALUES (?, ?, 'mentions', 1.0, '2026-12-01T00:00:00Z', ?)",
                (chat_nids[f"chat_{i}"], hub_id, now),
            )

        # Shared entity with df=7 (< 7.5 so NOT a stop-hub): 5 noisy room-1 chats (weight 4.0) + 2 quiet room-7 chats (weight 1.2)
        # Plus duplicate timestamp rows on chat_0 to verify folding!
        shared_id = add_ent("core_architecture")
        for t in range(3):
            con.execute(
                "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at, last_fired_at) "
                "VALUES (?, ?, 'mentions', 2.0, ?, ?, ?)",
                (chat_nids["chat_0"], shared_id, f"2026-12-01T0{t}:00:00Z", now, f"2026-12-05T0{t}:00:00Z"),
            )
        for i in range(1, 5):
            con.execute(
                "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at) "
                "VALUES (?, ?, 'mentions', 4.0, '2026-12-01T00:00:00Z', ?)",
                (chat_nids[f"chat_{i}"], shared_id, now),
            )
        for i in (22, 23):  # Quiet room 7
            con.execute(
                "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at) "
                "VALUES (?, ?, 'mentions', 1.2, '2026-12-01T00:00:00Z', ?)",
                (chat_nids[f"chat_{i}"], shared_id, now),
            )

        # 4. Excess degree on chat_0 (25 distinct multi-mention entities, capped to max_deg_chat=16)
        for j in range(25):
            eid = add_ent(f"chat0_ent_{j}")
            # Connect to chat_0 and chat_1 so df=2 (not single-mention noise)
            con.execute(
                "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at) "
                "VALUES (?, ?, 'mentions', ?, '2026-12-01T00:00:00Z', ?)",
                (chat_nids["chat_0"], eid, 1.1 + j * 0.05, now),
            )
            con.execute(
                "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at) "
                "VALUES (?, ?, 'mentions', 1.1, '2026-12-01T00:00:00Z', ?)",
                (chat_nids["chat_1"], eid, now),
            )

        con.commit()
        before_count = con.execute("SELECT COUNT(*) FROM kg_edges").fetchone()[0]

        # Dry run must not mutate DB
        dry = prune_kg_edges(con, max_deg_chat=16, max_deg_ent=4, max_df_ratio=0.15, dry_run=True)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM kg_edges").fetchone()[0], before_count)
        self.assertEqual(dry["before_edges"], before_count)
        self.assertGreater(dry["folded"], 0)
        self.assertGreater(dry["stop_hubs_removed"], 0)

        # Real prune with max_deg_ent=4 to exercise entity degree cap + quiet-room reservation
        res = prune_kg_edges(con, max_deg_chat=16, max_deg_ent=4, max_df_ratio=0.15, dry_run=False)
        self.assertEqual(res["before_edges"], before_count)
        self.assertGreater(res["folded"], 0)
        self.assertGreater(res["stop_hubs_removed"], 0)
        self.assertGreater(res["degree_pruned"], 0)

        # Verify duplicate rows on (chat_0, shared_id) folded with MIN(valid_from), MAX(last_fired_at), weight capped at 5.0
        folded_row = con.execute(
            "SELECT valid_from, last_fired_at, base_weight FROM kg_edges WHERE src_id = ? AND dst_id = ?",
            (chat_nids["chat_0"], shared_id),
        ).fetchone()
        self.assertIsNotNone(folded_row)
        self.assertEqual(folded_row[0], "2026-12-01T00:00:00Z")
        self.assertEqual(folded_row[1], "2026-12-05T02:00:00Z")
        self.assertAlmostEqual(folded_row[2], 5.0, places=4)

        # Verify stop-hub removed completely
        hub_remaining = con.execute(
            "SELECT COUNT(*) FROM kg_edges WHERE dst_id = ? OR src_id = ?", (hub_id, hub_id)
        ).fetchone()[0]
        self.assertEqual(hub_remaining, 0)

        # Verify quiet room 7 retained its 2 edges on shared_id despite lower weight than noisy room 1!
        quiet_remaining = con.execute(
            "SELECT COUNT(*) FROM kg_edges WHERE dst_id = ? AND src_id IN (?, ?)",
            (shared_id, chat_nids["chat_22"], chat_nids["chat_23"]),
        ).fetchone()[0]
        self.assertEqual(quiet_remaining, 2)

        # Verify >80% reduction on a heavily bloated duplicate/noise graph
        con2 = _make_db()
        for i in range(25):
            con2.execute(
                "INSERT INTO kg_nodes (id, node_type, ref_id, label, created_at) VALUES (?, 'chat', ?, ?, ?)",
                (i + 1, f"c{i}", f"c{i}", now),
            )
        con2.execute(
            "INSERT INTO kg_nodes (id, node_type, ref_id, label, created_at) VALUES (100, 'entity_key', 'stop_hub', 'stop_hub', ?)",
            (now,),
        )
        con2.execute(
            "INSERT INTO kg_nodes (id, node_type, ref_id, label, created_at) VALUES (101, 'entity_key', 'good_ent', 'good_ent', ?)",
            (now,),
        )
        # 200 duplicate stop-hub edges + 100 single-mention noise edges + 10 duplicate good edges -> ~2 surviving edges (>98% reduction)
        for i in range(1, 21):
            for t in range(10):
                con2.execute(
                    "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at) "
                    "VALUES (?, 100, 'mentions', 1.0, ?, ?)",
                    (i, f"2026-12-01T00:{t:02d}:00Z", now),
                )
        for j in range(100):
            nid = 200 + j
            con2.execute(
                "INSERT INTO kg_nodes (id, node_type, ref_id, label, created_at) VALUES (?, 'entity_key', ?, ?, ?)",
                (nid, f"n_{j}", f"n_{j}", now),
            )
            con2.execute(
                "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at) "
                "VALUES (?, ?, 'mentions', 1.0, '2026-12-01T00:00:00Z', ?)",
                ((j % 20) + 1, nid, now),
            )
        for cid in (1, 2):
            for t in range(5):
                con2.execute(
                    "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at) "
                    "VALUES (?, 101, 'mentions', 1.0, ?, ?)",
                    (cid, f"2026-12-01T00:{t:02d}:00Z", now),
                )
        con2.commit()
        bloat_res = prune_kg_edges(con2, max_deg_chat=16, max_deg_ent=48, max_df_ratio=0.15)
        self.assertGreater(bloat_res["reduction_pct"], 80.0)
        self.assertEqual(bloat_res["after_edges"], 2)


class TestMemoryGuardSBLWY777(unittest.TestCase):
    def test_polarity_analyzer_preference_inversion(self) -> None:
        pa = PolarityAnalyzer()
        res = pa.analyze(
            "API Style: Prefer GraphQL over REST for all client queries.",
            "API Style: Prefer REST over GraphQL for all client queries.",
        )
        self.assertTrue(res.has_conflict)
        self.assertTrue(res.is_supersession)
        self.assertIn("preference_inversion", res.signals)
        self.assertGreaterEqual(res.score, 0.70)

    def test_hybrid_recency_q0_invariant_and_q6_monotonic_no_zombie(self) -> None:
        self.assertEqual(len(OMEGA_TIERS), 7)
        self.assertEqual(len(TIER_HALF_LIVES_DAYS), 7)

        # Q0 frozen invariant at 180 days (and 1000 days)
        self.assertEqual(hybrid_recency(0, 0.0), 1.0)
        self.assertEqual(hybrid_recency(0, 180.0), 1.0)
        self.assertEqual(hybrid_recency(0, 1000.0), 1.0)

        # Q6 strictly monotonic with zero zombie resurrection at day 55
        prev = hybrid_recency(6, 0.0)
        self.assertAlmostEqual(prev, 1.0, places=6)
        for day in range(1, 120):
            val = hybrid_recency(6, float(day))
            self.assertLessEqual(val, prev, f"Zombie wrap-around detected at day {day}: {val} > {prev}")
            self.assertGreaterEqual(val, 0.0)
            prev = val

        # Day 55 specifically must be tiny and strictly <= day 50 and >= day 60
        d50 = hybrid_recency(6, 50.0)
        d55 = hybrid_recency(6, 55.0)
        d60 = hybrid_recency(6, 60.0)
        self.assertLess(d55, 0.01)
        self.assertLessEqual(d55, d50)
        self.assertLessEqual(d60, d55)

    def test_evaluate_write_gate_all_actions(self) -> None:
        con = _make_db()
        guard = MemoryLifecycleGuard(con)
        guard.ensure_schema()

        # 1. ignore: short chatter
        g_short = guard.evaluate_write_gate("hi", "ok sounds good", category="general")
        self.assertEqual(g_short["action"], "ignore")
        self.assertIsNone(g_short["target_id"])

        # Short rule/decision is NOT ignored as chatter
        g_short_rule = guard.evaluate_write_gate("Rule", "Always use WAL mode.", category="rule")
        self.assertEqual(g_short_rule["action"], "save")

        # 2. ignore: stack trace
        tb = (
            "Traceback (most recent call last):\n"
            '  File "ctx/server.py", line 42, in handle\n'
            "    raise ValueError('boom')\n"
            "ValueError: boom"
        )
        g_tb = guard.evaluate_write_gate("Error log", tb, category="debug")
        self.assertEqual(g_tb["action"], "ignore")

        # 3. save: novel fact
        g_save = guard.evaluate_write_gate(
            "API Transport",
            "Prefer GraphQL over REST for frontend client queries and schema stitching.",
            entity_key="api_transport",
            tags="backend",
            category="decision",
        )
        self.assertEqual(g_save["action"], "save")
        self.assertIsNone(g_save["target_id"])
        self.assertEqual(g_save["omega_tier"], 2)

        # Insert the note so subsequent evaluations match it
        now = "2026-12-11T00:00:00Z"
        cur = con.execute(
            "INSERT INTO memory_notes (title, content, tags, category, entity_key, status, room_id, omega_tier, memory_tier, created, updated) "
            "VALUES (?, ?, ?, ?, ?, 'active', ?, ?, 'active', ?, ?)",
            (
                "API Transport",
                "Prefer GraphQL over REST for frontend client queries and schema stitching.",
                "backend",
                "decision",
                "api_transport",
                g_save["room_id"],
                g_save["omega_tier"],
                now,
                now,
            ),
        )
        note_id = int(cur.lastrowid)
        con.commit()

        # 4. ignore: near-identical active note (jaccard >= 0.85, no polarity conflict)
        g_dup = guard.evaluate_write_gate(
            "API Transport",
            "Prefer GraphQL over REST for frontend client queries and schema stitching.",
            entity_key="api_transport",
            tags="backend",
            category="decision",
        )
        self.assertEqual(g_dup["action"], "ignore")
        self.assertEqual(g_dup["target_id"], note_id)

        # 5. flip_opposite: preference inversion on unlocked note
        g_flip = guard.evaluate_write_gate(
            "API Transport",
            "Prefer REST over GraphQL for frontend client queries due to caching.",
            entity_key="api_transport",
            tags="backend",
            category="decision",
        )
        self.assertEqual(g_flip["action"], "flip_opposite")
        self.assertEqual(g_flip["target_id"], note_id)

        # 6. blocked_locked: same inversion after locking note
        guard.set_pin_lock(note_id, pinned=True, locked=True)
        g_locked = guard.evaluate_write_gate(
            "API Transport",
            "Prefer REST over GraphQL for frontend client queries due to caching.",
            entity_key="api_transport",
            tags="backend",
            category="decision",
        )
        self.assertEqual(g_locked["action"], "blocked_locked")
        self.assertEqual(g_locked["target_id"], note_id)

        # 7. update: numeric parameter drift on unlocked note
        cur2 = con.execute(
            "INSERT INTO memory_notes (title, content, tags, category, entity_key, status, room_id, omega_tier, memory_tier, created, updated) "
            "VALUES (?, ?, ?, ?, ?, 'active', 3, 2, 'active', ?, ?)",
            (
                "Cache Timeout",
                "Set redis_timeout = 30s for all background sync workers.",
                "cache",
                "decision",
                "redis_timeout",
                now,
                now,
            ),
        )
        cache_id = int(cur2.lastrowid)
        con.commit()
        g_upd = guard.evaluate_write_gate(
            "Cache Timeout",
            "Set redis_timeout = 60s for all background sync workers.",
            entity_key="redis_timeout",
            tags="cache",
            category="decision",
        )
        self.assertEqual(g_upd["action"], "update")
        self.assertEqual(g_upd["target_id"], cache_id)

    def test_enforce_room_cap_preserves_quiet_room_under_flood(self) -> None:
        con = _make_db()
        guard = MemoryLifecycleGuard(con)
        guard.ensure_schema()

        quiet_room = route_room("Quiet Project", tags="quiet_proj", topic_id=12)
        flood_room = route_room("Busy Sprint", tags="busy_sprint", topic_id=5)
        self.assertNotEqual(quiet_room, flood_room)

        # Seed 5 active rules in quiet_room
        for i in range(5):
            ts = f"2026-12-01T00:0{i}:00Z"
            con.execute(
                "INSERT INTO memory_notes (title, content, tags, category, status, room_id, omega_tier, memory_tier, created, updated) "
                "VALUES (?, ?, 'quiet_proj', 'rule', 'active', ?, 1, 'active', ?, ?)",
                (f"Quiet Rule {i}", f"Important invariant rule number {i} for quiet project.", quiet_room, ts, ts),
            )

        # Flood 50 notes into flood_room (1 pinned, 49 unpinned)
        for i in range(50):
            ts = f"2026-12-10T00:{i:02d}:00Z"
            pinned = 1 if i == 0 else 0
            con.execute(
                "INSERT INTO memory_notes (title, content, tags, category, status, pinned, room_id, omega_tier, memory_tier, created, updated) "
                "VALUES (?, ?, 'busy_sprint', 'debug', 'active', ?, ?, 5, 'active', ?, ?)",
                (f"Flood Note {i}", f"Debugging observation number {i} during sprint flood.", pinned, flood_room, ts, ts),
            )
        con.commit()

        demoted = guard.enforce_room_cap(flood_room, workspace="default", max_slots=7)
        self.assertEqual(len(demoted), 43)

        # Flood room has exactly 7 active notes (1 pinned + 6 newest unpinned) and 43 l3_archived
        flood_active = con.execute(
            "SELECT COUNT(*) FROM memory_notes WHERE room_id = ? AND memory_tier = 'active'",
            (flood_room,),
        ).fetchone()[0]
        flood_archived = con.execute(
            "SELECT COUNT(*) FROM memory_notes WHERE room_id = ? AND memory_tier = 'l3_archived'",
            (flood_room,),
        ).fetchone()[0]
        pinned_tier = con.execute(
            "SELECT memory_tier FROM memory_notes WHERE room_id = ? AND pinned = 1",
            (flood_room,),
        ).fetchone()[0]
        self.assertEqual(flood_active, 7)
        self.assertEqual(flood_archived, 43)
        self.assertEqual(pinned_tier, "active")

        # Quiet room is 100% preserved!
        quiet_active = con.execute(
            "SELECT COUNT(*) FROM memory_notes WHERE room_id = ? AND memory_tier = 'active'",
            (quiet_room,),
        ).fetchone()[0]
        self.assertEqual(quiet_active, 5)


class TestTieredRecallAndMorningRadar(unittest.TestCase):
    def test_fast_recall_active_first_and_l3_fallback(self) -> None:
        con = _make_db()
        MemoryLifecycleGuard.ensure_schema(con)
        now = "2026-12-11T00:00:00Z"

        # 1 active note + 2 l3_archived notes matching "symplectic"
        con.execute(
            "INSERT INTO memory_notes (title, content, tags, status, memory_tier, created, updated) "
            "VALUES ('Active Symplectic Rule', 'Use clamped symplectic clock for working memory.', 'clock', 'active', 'active', ?, ?)",
            (now, now),
        )
        con.execute(
            "INSERT INTO memory_notes (title, content, tags, status, memory_tier, created, updated) "
            "VALUES ('Archived Symplectic Draft 1', 'Early symplectic clock prototype note.', 'clock', 'active', 'l3_archived', ?, ?)",
            (now, now),
        )
        con.execute(
            "INSERT INTO memory_notes (title, content, tags, status, memory_tier, created, updated) "
            "VALUES ('Archived Symplectic Draft 2', 'Second symplectic clock archive note.', 'clock', 'active', 'l3_archived', ?, ?)",
            (now, now),
        )
        con.commit()

        svc = FastRecallService(con)
        # top_k=1 -> only active note returned
        res1 = svc.match_draft("clamped symplectic clock working memory", top_k=1)
        self.assertEqual(len(res1["note_hits"]), 1)
        self.assertEqual(res1["note_hits"][0]["title"], "Active Symplectic Rule")

        # top_k=3 -> active note first, followed by l3_archived fallback
        svc.clear_cache()
        res3 = svc.match_draft("clamped symplectic clock working memory", top_k=3)
        self.assertEqual(len(res3["note_hits"]), 3)
        self.assertEqual(res3["note_hits"][0]["title"], "Active Symplectic Rule")

        # Legacy DB without memory_tier column still works
        legacy_con = _make_db()
        legacy_con.execute(
            "INSERT INTO memory_notes (title, content, tags, status, created, updated) "
            "VALUES ('Legacy Symplectic Note', 'Legacy database note about symplectic clocks.', 'clock', 'active', ?, ?)",
            (now, now),
        )
        legacy_con.commit()
        legacy_res = FastRecallService(legacy_con).match_draft("symplectic clocks legacy note", top_k=2)
        self.assertEqual(len(legacy_res["note_hits"]), 1)

    def test_baton_handoff_active_first_and_l3_fallback(self) -> None:
        con = _make_db()
        MemoryLifecycleGuard.ensure_schema(con)
        now = "2026-12-11T00:00:00Z"

        con.execute(
            "INSERT INTO memory_notes (title, content, tags, category, status, memory_tier, created, updated) "
            "VALUES ('Active Graph Rule', 'Enforce bounded degree on graph edges.', 'graph', 'rule', 'active', 'active', ?, ?)",
            (now, now),
        )
        con.execute(
            "INSERT INTO memory_notes (title, content, tags, category, status, memory_tier, created, updated) "
            "VALUES ('Archived Graph Rule', 'Old graph edge pruning experiment.', 'graph', 'rule', 'active', 'l3_archived', ?, ?)",
            (now, now),
        )
        con.commit()

        builder = BatonHandoffBuilder(con)
        hits_1 = builder._fetch_matching_notes({"graph", "edges", "pruning"}, workspace="default", max_notes=1)
        self.assertEqual(len(hits_1), 1)
        self.assertIn("Active Graph Rule", hits_1[0])

        hits_2 = builder._fetch_matching_notes({"graph", "edges", "pruning"}, workspace="default", max_notes=2)
        self.assertEqual(len(hits_2), 2)
        self.assertIn("Active Graph Rule", hits_2[0])
        self.assertIn("Archived Graph Rule", hits_2[1])

    def test_open_loop_extractor_enforces_max_two_per_room(self) -> None:
        con = _make_db()
        # 6 open-loop chats in busy room 5 (topic_id=5) + 3 open-loop chats in room 12 + 2 in room 20
        specs = (
            [(f"busy_{i}", 5, f"2026-12-11T10:{i:02d}:00Z", 15) for i in range(6)]
            + [(f"projB_{i}", 12, f"2026-12-11T09:{i:02d}:00Z", 6) for i in range(3)]
            + [(f"projC_{i}", 20, f"2026-12-11T08:{i:02d}:00Z", 4) for i in range(2)]
        )
        for cid, tid, upd, n_msgs in specs:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, topic_id, workspace) "
                "VALUES (?, 'claude', ?, ?, ?, ?, ?, 'default')",
                (cid, f"Thread {cid}", upd, upd, n_msgs, tid),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, 0, 'user', ?, ?)",
                (cid, upd, f"TODO: still need to finish next steps for {cid}?"),
            )
        con.commit()

        extractor = OpenLoopExtractor(con)
        loops = extractor.extract(since_iso="2026-12-10T00:00:00Z", workspace="default", limit=10)

        counts_by_room: dict[int, int] = {}
        for item in loops:
            rid = item["room_id"]
            counts_by_room[rid] = counts_by_room.get(rid, 0) + 1

        self.assertEqual(counts_by_room.get(5, 0), 2)
        self.assertEqual(counts_by_room.get(12, 0), 2)
        self.assertEqual(counts_by_room.get(20, 0), 2)
        self.assertEqual(len(loops), 6)


if __name__ == "__main__":
    unittest.main()

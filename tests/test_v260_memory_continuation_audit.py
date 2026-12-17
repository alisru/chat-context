"""Chat Context v2.6.0 — Memory, KG, Morning Radar & Chat Continuation Audit Tests.

Covers:
- ctx/chat_continuation.py: zlib-compressed message & canvas decoding across all paths,
  TBE open-loop extraction vs UI chrome / short / empty chats, missing chat_id & empty DBs,
  canvas summary truncation, and KG shared-entity cross-session reflection.
- ctx/morning_radar.py: empty DBs, compressed messages & canvases, short-reply open-loop
  closure, stalled-idea edge cases (blank updated, legacy schema, limit<=0, chrome preview).
- ctx/memory_guard.py: pinned/locked protection (including cascade_delete force semantics),
  cascading delete on cycles and legacy schemas without valid_to, room cap edge cases,
  and PolarityAnalyzer on empty/None/malformed inputs.
- ctx/graph.py: entity hygiene (CANVAS markers, slash stopwords, non-alnum), empty DBs,
  degree pruning (including max_deg_ent=0), and stop-hub folding.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3
import unittest

from ctx.chat_continuation import AdaptiveTurnSampler, ChatContinuationEngine, ChatResolver
from ctx.db import SCHEMA, V170_GRAPH_AND_FTS_SCHEMA
from ctx.graph import (
    extract_entities_from_text,
    graph_context,
    index_chat_graph,
    ppr_rank,
    prune_kg_edges,
    record_co_retrieval,
    reset_co_retrieval_buffer,
)
from ctx.memory_guard import MemoryLifecycleGuard, PolarityAnalyzer
from ctx.morning_radar import (
    IdeaLifecycleAnalyzer,
    MorningRadarCompiler,
    OpenLoopExtractor,
    OrphanCanvasExtractor,
)
from ctx.storage_codec import compress_text


def _make_full_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(SCHEMA)
    con.executescript(V170_GRAPH_AND_FTS_SCHEMA)
    return con


def _iso_ago(days: int = 0, hours: int = 0) -> str:
    dt = datetime.now(timezone.utc) - timedelta(days=days, hours=hours)
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


class TestChatContinuationAudit(unittest.TestCase):
    def test_compressed_messages_decoded_in_continue_chat_fallback_and_reflection(self) -> None:
        con = _make_full_db()
        t_old = _iso_ago(hours=6)
        t_new = _iso_ago(hours=2)

        # Long texts so compress_text produces zlib BLOBs (min_bytes=128)
        msg_u1 = (
            "We need to design the quantum_flux_capacitor pipeline for Chat Context. "
            "Let us make sure all sqlite WAL checkpoints and vector indices remain fast "
            "and lossless even under heavy concurrent writes and background sync jobs."
        )
        msg_a1 = (
            "Decided: we will use SQLite WAL mode with periodic passive checkpoints for "
            "the quantum_flux_capacitor pipeline. TODO: still need to benchmark the int8 "
            "residual codec latency on 50k chunks before shipping the release?"
        )
        blob_u1 = compress_text(msg_u1)
        blob_a1 = compress_text(msg_a1)
        self.assertIsInstance(blob_u1, bytes)
        self.assertIsInstance(blob_a1, bytes)

        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, topic_id, workspace) "
            "VALUES ('c_comp', 'claude', 'Generic Session', ?, ?, 2, 7, 'default')",
            (t_old, t_old),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c_comp', 0, 'user', ?, ?)",
            (t_old, blob_u1),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c_comp', 1, 'assistant', ?, ?)",
            (t_old, blob_a1),
        )

        # Related newer chat with compressed message
        rel_msg = (
            "Updated the quantum_flux_capacitor pipeline to use packed int4 residuals "
            "and verified that latency stayed under 12 milliseconds across all 50k chunks "
            "in the automated regression benchmark suite."
        )
        blob_rel = compress_text(rel_msg)
        self.assertIsInstance(blob_rel, bytes)
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, topic_id, workspace) "
            "VALUES ('c_rel', 'gemini', 'Followup Session', ?, ?, 1, 7, 'default')",
            (t_new, t_new),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c_rel', 0, 'assistant', ?, ?)",
            (t_new, blob_rel),
        )

        # Compressed canvas + NULL-content canvas
        long_canvas = ("Architecture specification for quantum_flux_capacitor. " * 20).strip()
        blob_canvas = compress_text(long_canvas)
        self.assertIsInstance(blob_canvas, bytes)
        con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated) "
            "VALUES ('cv_comp', 'c_comp', 'Flux Spec', ?, 'document', '', 'default', ?)",
            (blob_canvas, t_old),
        )
        con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated) "
            "VALUES ('cv_null', 'c_comp', '', '', NULL, NULL, 'default', ?)",
            (t_old,),
        )
        con.commit()

        # 1. Fallback message search must find chat via compressed message BLOB (even without chunks_fts)
        resolver = ChatResolver(con)
        match, _ = resolver.resolve("quantum_flux_capacitor")
        self.assertIsNotNone(match)
        self.assertEqual(match.chat_id, "c_comp")
        self.assertEqual(match.match_reason, "message_compressed_fallback")

        # 2. continue_chat decodes messages, canvases, truncates canvas excerpt <= 240, and decodes reflection
        engine = ChatContinuationEngine(con)
        res = engine.continue_chat("c_comp")
        self.assertTrue(res["found"])
        self.assertIn("quantum_flux_capacitor", res["original_goal"])
        self.assertTrue(any("benchmark" in loop.lower() for loop in res["open_loops"]))

        canvases_by_id = {c["id"]: c for c in res["linked_canvases"]}
        self.assertIn("cv_comp", canvases_by_id)
        self.assertIn("Architecture specification", canvases_by_id["cv_comp"]["excerpt"])
        self.assertLessEqual(len(canvases_by_id["cv_comp"]["excerpt"]), 240)
        self.assertTrue(canvases_by_id["cv_comp"]["excerpt"].endswith("..."))
        self.assertEqual(canvases_by_id["cv_null"]["title"], "")
        self.assertEqual(canvases_by_id["cv_null"]["excerpt"], "")

        rel_sessions = res["cross_session_reflection"]["related_sessions"]
        self.assertEqual(len(rel_sessions), 1)
        self.assertEqual(rel_sessions[0]["chat_id"], "c_rel")
        self.assertTrue(
            any("quantum_flux_capacitor" in u for u in rel_sessions[0]["potential_updates_or_conflicts"])
        )

    def test_open_loops_and_goal_ignore_ui_chrome_stubs_and_handle_empty_short_chats(self) -> None:
        con = _make_full_db()
        now = _iso_ago(hours=1)
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) "
            "VALUES ('c_chrome', 'gemini', 'Chrome Audit', ?, ?, 3, 'default')",
            (now, now),
        )
        # Turn 0: pure chrome stub, Turn 1: real user question, Turn 2: trailing assistant chrome stub
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c_chrome', 0, 'user', ?, 'hungh0 Pro\nNew chat')",
            (now,),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c_chrome', 1, 'user', ?, ?)",
            (now, "Should we migrate the vector index to symmetric int8 quantization?"),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c_chrome', 2, 'assistant', ?, 'hungh0 Pro\nShow thinking\nThought for 5s')",
            (now,),
        )
        # Empty chat (0 messages)
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) "
            "VALUES ('c_empty', 'claude', 'Empty Thread', ?, ?, 0, 'default')",
            (now, now),
        )
        con.commit()

        engine = ChatContinuationEngine(con)
        res = engine.continue_chat("c_chrome", include_related_sessions=False)
        self.assertTrue(res["found"])
        self.assertIn("symmetric int8 quantization", res["original_goal"])
        # Trailing chrome-only assistant turn must NOT falsely mark Turn 1 as answered
        self.assertTrue(any("symmetric int8 quantization" in loop for loop in res["open_loops"]))

        res_empty = engine.continue_chat("c_empty", include_related_sessions=False)
        self.assertTrue(res_empty["found"])
        self.assertEqual(res_empty["original_goal"], "")
        self.assertEqual(res_empty["open_loops"], [])
        self.assertEqual(res_empty["sampling"]["total_turns"], 0)

    def test_missing_chat_id_and_empty_database(self) -> None:
        empty_con = sqlite3.connect(":memory:")
        engine = ChatContinuationEngine(empty_con)
        res_missing = engine.continue_chat("does_not_exist")
        self.assertFalse(res_missing["found"])
        self.assertEqual(res_missing["alternate_matches"], [])

        # AdaptiveTurnSampler handles None idx/role safely
        plan = AdaptiveTurnSampler().sample([{"idx": None, "role": None, "text": "hello world"}])
        self.assertEqual(plan.total_turns, 1)
        self.assertEqual(plan.turns[0].idx, 0)
        self.assertEqual(plan.turns[0].role, "unknown")

    def test_cross_session_kg_shared_entity_lookup(self) -> None:
        con = _make_full_db()
        now = _iso_ago(hours=1)
        for cid, title in (("c_kg1", "Alpha Thread"), ("c_kg2", "Beta Thread")):
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) "
                "VALUES (?, 'claude', ?, ?, ?, 1, 'default')",
                (cid, title, now, now),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, 0, 'user', ?, ?)",
                (cid, now, "We decided to optimize `symplectic_integrator` for accuracy."),
            )
            index_chat_graph(
                con,
                cid,
                [{"idx": 0, "text": "We decided to optimize `symplectic_integrator` for accuracy."}],
                [],
            )
        con.commit()

        res = ChatContinuationEngine(con).continue_chat("c_kg1", include_related_sessions=True)
        rel = res["cross_session_reflection"]["related_sessions"]
        self.assertEqual(len(rel), 1)
        self.assertEqual(rel[0]["chat_id"], "c_kg2")
        self.assertIn("shared entities: symplectic_integrator", rel[0]["relation_reason"])


class TestMorningRadarAudit(unittest.TestCase):
    def test_empty_db_and_missing_messages_table_do_not_crash(self) -> None:
        empty_con = sqlite3.connect(":memory:")
        radar = MorningRadarCompiler(empty_con).compile_window(hours=72, limit=5)
        self.assertEqual(radar["counts"], {"open_loops": 0, "topic_bursts": 0, "orphan_canvases": 0})

        stalled = IdeaLifecycleAnalyzer(empty_con).find_stalled_ideas(min_turns=4, days_quiet=7)
        self.assertEqual(stalled["count"], 0)
        self.assertEqual(stalled["stalled_ideas"], [])

        # Negative limit returns empty
        radar_neg = MorningRadarCompiler(empty_con).compile_window(hours=72, limit=-3)
        self.assertEqual(radar_neg["open_loops"], [])
        stalled_neg = IdeaLifecycleAnalyzer(empty_con).find_stalled_ideas(limit=-1)
        self.assertEqual(stalled_neg["stalled_ideas"], [])

        # DB with chats table but no messages table
        partial = sqlite3.connect(":memory:")
        partial.execute("CREATE TABLE chats (id TEXT PRIMARY KEY, source TEXT, title TEXT, updated TEXT, n_msgs INT)")
        partial.execute("INSERT INTO chats VALUES ('c1', 'claude', 'Test', ?, 5)", (_iso_ago(hours=2),))
        partial.commit()
        loops = OpenLoopExtractor(partial).extract(since_iso=_iso_ago(hours=24))
        self.assertEqual(loops, [])

    def test_compressed_canvas_and_short_assistant_closure(self) -> None:
        con = _make_full_db()
        now = _iso_ago(hours=2)

        # Chat 1: user asks question, assistant replies with a genuine short reply ("Done, fixed.")
        # Should NOT be flagged as unanswered_user_turn!
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) "
            "VALUES ('c_closed', 'claude', 'Login Bug', ?, ?, 2, 'default')",
            (now, now),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c_closed', 0, 'user', ?, ?)",
            (now, "Can you fix the broken OAuth callback redirect?"),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c_closed', 1, 'assistant', ?, 'Done, fixed.')",
            (now,),
        )

        # Chat 2: compressed open loop + compressed orphan canvas
        long_loop = (
            "TODO: we still need to verify the full end-to-end backup restore procedure "
            "for compressed SQLite databases and confirm checksum parity across all tables "
            "before tagging the final release candidate?"
        )
        blob_loop = compress_text(long_loop)
        self.assertIsInstance(blob_loop, bytes)
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) "
            "VALUES ('c_open', 'claude', 'Backup Audit', ?, ?, 3, 'default')",
            (now, now),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c_open', 0, 'user', ?, ?)",
            (now, blob_loop),
        )

        long_cv = ("Compressed orphan canvas body detailing the storage migration plan. " * 6).strip()
        blob_cv = compress_text(long_cv)
        self.assertIsInstance(blob_cv, bytes)
        con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated) "
            "VALUES ('cv_z', 'c_open', 'Migration Plan', ?, 'document', '', 'default', ?)",
            (blob_cv, now),
        )
        con.commit()

        loops = OpenLoopExtractor(con).extract(since_iso=_iso_ago(hours=24), workspace="default")
        loop_ids = [item["chat_id"] for item in loops]
        self.assertIn("c_open", loop_ids)
        self.assertNotIn("c_closed", loop_ids)

        orphans = OrphanCanvasExtractor(con).extract(since_iso=_iso_ago(hours=24), workspace="default")
        self.assertEqual(len(orphans), 1)
        self.assertEqual(orphans[0]["canvas_id"], "cv_z")
        self.assertIn("Compressed orphan canvas body", orphans[0]["preview"])

    def test_stalled_ideas_excludes_blank_updated_and_supports_legacy_schema(self) -> None:
        con = sqlite3.connect(":memory:")
        # Legacy schema without workspace or url columns on chats
        con.execute("CREATE TABLE chats (id TEXT PRIMARY KEY, source TEXT, title TEXT, updated TEXT, n_msgs INT, topic_id INT)")
        con.execute("CREATE TABLE topics (id INTEGER PRIMARY KEY, name TEXT)")
        con.execute("CREATE TABLE canvases (id TEXT PRIMARY KEY, chat_id TEXT)")
        con.execute("CREATE TABLE messages (chat_id TEXT, idx INT, role TEXT, ts TEXT, text BLOB)")

        old_ts = _iso_ago(days=25)
        con.execute("INSERT INTO chats VALUES ('c_blank', 'claude', 'Blank Updated', '', 10, NULL)")
        con.execute("INSERT INTO chats VALUES ('c_stalled', 'claude', 'Stalled Roadmap', ?, 8, NULL)", (old_ts,))
        long_plan = (
            "Architecture roadmap phase 1 milestone: implement the distributed cache pipeline "
            "with schema migration checklist and prototype benchmark harness for evaluation."
        )
        con.execute("INSERT INTO messages VALUES ('c_stalled', 0, 'user', ?, ?)", (old_ts, compress_text(long_plan)))
        con.execute("INSERT INTO messages VALUES ('c_stalled', 1, 'assistant', ?, 'hungh0 Pro\nShow thinking')", (old_ts,))
        con.commit()

        res = IdeaLifecycleAnalyzer(con).find_stalled_ideas(min_turns=6, days_quiet=14, workspace="default")
        ids = [item["chat_id"] for item in res["stalled_ideas"]]
        self.assertEqual(ids, ["c_stalled"])
        self.assertIn("Architecture roadmap", res["stalled_ideas"][0]["last_turn_preview"])


class TestMemoryGuardAudit(unittest.TestCase):
    def test_polarity_analyzer_handles_none_empty_and_malformed_inputs(self) -> None:
        pa = PolarityAnalyzer()
        for a, b in ((None, None), ("", "Always use SQLite"), ("Always use SQLite", "   "), (12345, None)):
            res = pa.analyze(a, b)  # type: ignore[arg-type]
            self.assertFalse(res.has_conflict)
            self.assertEqual(res.signals, [])

        # Deduplicated signals when both directions trigger
        res_dup = pa.analyze(
            "Always use SQLite. Never use Redis.",
            "Never use SQLite. Always use Redis.",
        )
        self.assertTrue(res_dup.has_conflict)
        self.assertEqual(res_dup.signals.count("directive_polarity_flip"), 1)

    def test_empty_db_guards(self) -> None:
        empty_con = sqlite3.connect(":memory:")
        guard = MemoryLifecycleGuard(empty_con)
        self.assertEqual(guard.enforce_room_cap(0), [])
        self.assertFalse(guard.set_pin_lock(1, pinned=True)["ok"])
        allowed, _ = guard.can_modify(1)
        self.assertFalse(allowed)
        self.assertEqual(guard.scan_conflicts("Title", "Content"), [])
        self.assertFalse(guard.cascade_delete(1)["ok"])

    def test_cascade_delete_protects_locked_rules_handles_cycles_and_legacy_schema(self) -> None:
        # Legacy memory_notes schema without valid_to or workspace
        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE memory_notes ("
            "id INTEGER PRIMARY KEY, title TEXT, content TEXT, entity_key TEXT, "
            "status TEXT DEFAULT 'active', created TEXT, updated TEXT)"
        )
        guard = MemoryLifecycleGuard(con)
        guard.ensure_schema()

        now = _iso_ago(hours=1)
        con.execute("INSERT INTO memory_notes (id, title, content, status, created, updated) VALUES (1, 'Root Locked', 'Invariant rule', 'active', ?, ?)", (now, now))
        con.execute("INSERT INTO memory_notes (id, title, content, status, parent_id, created, updated) VALUES (2, 'Child', 'Derived note', 'active', 1, ?, ?)", (now, now))
        con.execute("INSERT INTO memory_notes (id, title, content, status, parent_id, created, updated) VALUES (3, 'Unlocked Root', 'Bad source', 'active', NULL, ?, ?)", (now, now))
        con.execute("INSERT INTO memory_notes (id, title, content, status, parent_id, created, updated) VALUES (4, 'Locked Child', 'Protected verbatim', 'active', 3, ?, ?)", (now, now))
        con.execute("INSERT INTO memory_notes (id, title, content, status, parent_id, created, updated) VALUES (5, 'Unlocked Child', 'Derived from bad', 'active', 3, ?, ?)", (now, now))
        # Introduce a cycle 5 -> 3 via parent_id on 3? No, keep 3 unlocked root and cycle 5 -> 5 is self-loop tested via 6 -> 5 -> 6
        con.execute("INSERT INTO memory_notes (id, title, content, status, parent_id, created, updated) VALUES (6, 'Grandchild', 'Cycle test', 'active', 5, ?, ?)", (now, now))
        con.commit()

        guard.set_pin_lock(1, pinned=True, locked=True)
        guard.set_pin_lock(4, pinned=True, locked=True)

        # Dry-run on locked root still previews full lineage
        dry = guard.cascade_delete(1, dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertEqual(dry["archived_note_ids"], [1, 2])
        self.assertEqual(dry["locked_note_ids"], [1])

        # Non-forced real cascade delete on locked root is blocked
        blocked = guard.cascade_delete(1, dry_run=False, force=False)
        self.assertFalse(blocked["ok"])
        self.assertTrue(blocked.get("blocked_locked"))
        self.assertEqual(con.execute("SELECT status FROM memory_notes WHERE id = 1").fetchone()[0], "active")

        # Non-forced real cascade delete on unlocked root archives unlocked descendants (3, 5, 6) and skips locked child (4)
        partial = guard.cascade_delete(3, dry_run=False, force=False)
        self.assertTrue(partial["ok"])
        self.assertEqual(partial["archived_note_ids"], [3, 5, 6])
        self.assertEqual(partial["skipped_locked_ids"], [4])
        self.assertEqual(con.execute("SELECT status FROM memory_notes WHERE id = 4").fetchone()[0], "active")
        self.assertEqual(con.execute("SELECT status FROM memory_notes WHERE id = 5").fetchone()[0], "archived")

        # Forced cascade delete archives locked root and child (even without valid_to column)
        forced = guard.cascade_delete(1, dry_run=False, force=True)
        self.assertTrue(forced["ok"])
        self.assertEqual(forced["archived_note_ids"], [1, 2])
        self.assertEqual(con.execute("SELECT status FROM memory_notes WHERE id = 1").fetchone()[0], "archived")


class TestKnowledgeGraphAudit(unittest.TestCase):
    def setUp(self) -> None:
        reset_co_retrieval_buffer()

    def test_entity_hygiene_filters_canvas_markers_slash_stopwords_and_punct(self) -> None:
        text = (
            "Ignore [[CANVAS: Draft Spec]] and n/a, w/o, either/or, he/she, his/her, ../.., ---/---. "
            "Keep [[Real Wiki Link]] and `valid_sym` and core_module_key."
        )
        ents = extract_entities_from_text(text)
        refs = {(e["node_type"], e["ref_id"]) for e in ents}

        self.assertNotIn(("wikilink", "canvas: draft spec"), refs)
        for bad in ("n/a", "w/o", "either/or", "he/she", "his/her", "../..", "---/---"):
            self.assertNotIn(("entity_key", bad), refs)

        self.assertIn(("wikilink", "real wiki link"), refs)
        self.assertIn(("symbol", "valid_sym"), refs)
        self.assertIn(("entity_key", "core_module_key"), refs)

    def test_empty_db_and_invalid_seed_ref_are_safe(self) -> None:
        empty_con = sqlite3.connect(":memory:")
        self.assertEqual(graph_context(empty_con, "anything"), [])
        self.assertEqual(graph_context(empty_con, ""), [])
        self.assertEqual(graph_context(empty_con, None), [])  # type: ignore[arg-type]
        self.assertEqual(ppr_rank(empty_con, [1, 2]), {1: 0.5, 2: 0.5})
        self.assertEqual(record_co_retrieval(empty_con, 1, [2]), 0)
        pruned = prune_kg_edges(empty_con)
        self.assertEqual(pruned["before_edges"], 0)
        self.assertEqual(pruned["after_edges"], 0)

    def test_prune_kg_edges_respects_zero_max_deg_ent(self) -> None:
        con = _make_full_db()
        now = _iso_ago(hours=1)
        for i in range(3):
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, topic_id) VALUES (?, 'claude', ?, ?, ?, 2, ?)",
                (f"c{i}", f"Chat {i}", now, now, i + 1),
            )
            con.execute(
                "INSERT INTO kg_nodes (id, node_type, ref_id, label, created_at) VALUES (?, 'chat', ?, ?, ?)",
                (i + 1, f"c{i}", f"c{i}", now),
            )
        con.execute(
            "INSERT INTO kg_nodes (id, node_type, ref_id, label, created_at) VALUES (10, 'entity_key', 'shared_key', 'shared_key', ?)",
            (now,),
        )
        for i in range(1, 4):
            con.execute(
                "INSERT INTO kg_edges (src_id, dst_id, rel_type, base_weight, valid_from, created_at) "
                "VALUES (?, 10, 'mentions', 2.0, ?, ?)",
                (i, now, now),
            )
        con.commit()

        res = prune_kg_edges(con, max_deg_chat=16, max_deg_ent=0, dry_run=False)
        self.assertEqual(res["after_edges"], 0)
        self.assertEqual(res["degree_pruned"], 3)


if __name__ == "__main__":
    unittest.main()

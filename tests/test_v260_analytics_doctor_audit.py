"""Audit & regression tests for Agent 6 modules (Chat Context v2.6.0).

Covers:
  1. ctx/clipboard_packager.py  — compressed DB decoding, empty/missing chats, budget=0/small, XML/Markdown escaping
  2. ctx/council_and_lineage.py — empty DBs, single-platform DBs, missing timestamps, Concept Time-Machine (0-2 chats)
  3. ctx/prompt_dna_telemetry.py — empty DBs, single-day burst z-score safety, compressed messages, Antigravity log noise
  4. ctx/env_doctor.py          — run_doctor() on fresh/minimal environments, structured ok/warn/error counts, binary configs
  5. ctx/workspace_router.py    — path traversal, reserved names, symlink containment, safe workspace listing
"""

from __future__ import annotations

import math
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
import xml.etree.ElementTree as ET

from ctx.clipboard_packager import ClipboardPackager, PackedItem, _extract_best_excerpt
from ctx.council_and_lineage import ConceptLineageEngine, CouncilComparator
from ctx.env_doctor import ClaudeMdAdapter, ConfigSafetyProbe, EnvironmentDoctor, McpClientProbe, ProjectRulesMirror, SQLiteHealthProbe, run_doctor
from ctx.prompt_dna_telemetry import CognitiveTelemetryEngine, PromptDNAExtractor
from ctx.storage_codec import compress_text
from ctx.workspace_router import DEFAULT_WORKSPACE, WorkspaceRouter


def _make_full_schema_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(
        """
        CREATE TABLE chats (
            id TEXT PRIMARY KEY,
            source TEXT,
            title TEXT,
            started TEXT,
            updated TEXT,
            n_msgs INTEGER DEFAULT 0,
            topic_id INTEGER,
            workspace TEXT DEFAULT 'default',
            url TEXT DEFAULT ''
        );
        CREATE TABLE topics (
            id INTEGER PRIMARY KEY,
            name TEXT
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT,
            idx INTEGER,
            role TEXT,
            text BLOB,
            ts TEXT
        );
        CREATE TABLE chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id TEXT,
            idx INTEGER,
            text BLOB
        );
        CREATE TABLE canvases (
            id TEXT PRIMARY KEY,
            chat_id TEXT,
            title TEXT,
            content BLOB,
            type TEXT,
            updated TEXT,
            workspace TEXT DEFAULT 'default',
            file_path TEXT DEFAULT ''
        );
        CREATE TABLE memory_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            content BLOB,
            tags TEXT,
            status TEXT DEFAULT 'active',
            pinned INTEGER DEFAULT 0,
            updated TEXT,
            workspace TEXT DEFAULT 'default'
        );
        """
    )
    return con


class TestClipboardPackagerAudit(unittest.TestCase):
    def test_compressed_db_decoding_without_fts(self) -> None:
        con = _make_full_schema_db()
        blob_msg = compress_text("Use SQLite WAL mode with busy_timeout for concurrent local readers and writers.")
        blob_chunk = compress_text("Configuring SQLite WAL mode prevents database is locked errors under load.")
        blob_note = compress_text("Always enable PRAGMA journal_mode=WAL on Chat Context SQLite databases.")
        blob_canvas = compress_text("# SQLite WAL Architecture\nKeep WAL checkpoints small and predictable.")

        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs) VALUES (?, ?, ?, ?, ?, ?)",
            ("c1", "gemini", "WAL Tuning", "2026-01-01T10:00:00Z", "2026-01-01T10:05:00Z", 1),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, text, ts) VALUES (?, ?, ?, ?, ?)",
            ("c1", 0, "assistant", blob_msg, "2026-01-01T10:01:00Z"),
        )
        con.execute(
            "INSERT INTO chunks (chat_id, idx, text) VALUES (?, ?, ?)",
            ("c1", 0, blob_chunk),
        )
        con.execute(
            "INSERT INTO memory_notes (title, content, tags, status, pinned, updated) VALUES (?, ?, ?, 'active', 1, ?)",
            ("SQLite Rule", blob_note, "sqlite,wal", "2026-01-01T10:02:00Z"),
        )
        con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, updated) VALUES (?, ?, ?, ?, ?, ?)",
            ("cv1", "c1", "WAL Spec", blob_canvas, "markdown", "2026-01-01T10:03:00Z"),
        )
        con.commit()

        pk = ClipboardPackager(con)
        res = pk.pack_query("SQLite WAL", token_budget=1000, fmt="markdown")
        self.assertGreaterEqual(res["item_counts"]["notes"], 1)
        self.assertGreaterEqual(res["item_counts"]["canvases"], 1)
        self.assertGreaterEqual(res["item_counts"]["chats"], 1)
        self.assertIn("journal_mode=WAL", res["clipboard_text"])
        self.assertIn("database is locked", res["clipboard_text"])

        chat_pack = pk.pack_chats(["c1"], token_budget=1000, fmt="markdown")
        self.assertEqual(chat_pack["item_counts"]["chats"], 1)
        self.assertIn("busy_timeout", chat_pack["clipboard_text"])
        con.close()

    def test_empty_db_and_missing_chats(self) -> None:
        con = sqlite3.connect(":memory:")
        pk = ClipboardPackager(con)
        qres = pk.pack_query("anything", token_budget=400, fmt="markdown")
        self.assertEqual(qres["items"], [])
        self.assertEqual(qres["item_counts"], {"notes": 0, "canvases": 0, "chats": 0})

        cres = pk.pack_chats(["does-not-exist", "also-missing"], token_budget=400, fmt="plain")
        self.assertEqual(cres["items"], [])
        self.assertEqual(cres["item_counts"], {"notes": 0, "canvases": 0, "chats": 0})
        con.close()

    def test_token_budget_zero_and_tiny(self) -> None:
        con = _make_full_schema_db()
        con.execute(
            "INSERT INTO memory_notes (title, content, tags, status, pinned, updated) VALUES (?, ?, ?, 'active', 1, ?)",
            ("Note", "A" * 500, "test", "2026-01-01T00:00:00Z"),
        )
        con.commit()

        pk = ClipboardPackager(con)
        res_zero = pk.pack_query("Note", token_budget=0, fmt="markdown")
        self.assertEqual(res_zero["clipboard_text"], "")
        self.assertEqual(res_zero["estimated_tokens"], 0)
        self.assertEqual(res_zero["items"], [])

        res_neg = pk.pack(query="Note", budget_tokens=-50, fmt="xml")
        self.assertEqual(res_neg["clipboard_text"], "")
        self.assertEqual(res_neg["estimated_tokens"], 0)

        res_tiny = pk.pack_query("Note", token_budget=5, fmt="markdown")
        self.assertLessEqual(res_tiny["estimated_tokens"], 5)
        self.assertEqual(res_tiny["items"], [])

        self.assertEqual(_extract_best_excerpt("hello world", ["hello"], max_chars=0), "")
        con.close()

    def test_xml_and_markdown_escaping(self) -> None:
        con = _make_full_schema_db()
        pk = ClipboardPackager(con)
        item = PackedItem(
            kind="note",
            item_id='n<1>&"id"',
            title="Bad\n# Injected Heading <tag> & 'quote'",
            content="Body with <script>&\"'</script> and \x00\x07\ufffe ctrl chars",
            score=5.0,
            source="src\nline2",
            tags="a&b\nc",
            url="https://example.com/?a=1&b=2\nInjected",
        )

        xml_out = pk.get_adapter("xml").render('q < 1 & "x"\x00', [item], workspace="ws&1")
        root = ET.fromstring(xml_out)
        self.assertEqual(root.tag, "context_pack")
        self.assertEqual(root.attrib["workspace"], "ws&1")
        note_el = root.find("./memory_notes/note")
        self.assertIsNotNone(note_el)
        assert note_el is not None
        self.assertNotIn("\x00", note_el.text or "")
        self.assertNotIn("\ufffe", note_el.text or "")

        md_out = pk.get_adapter("markdown").render("Query\n## Fake", [item], workspace="ws\n# Hack")
        heading_lines = [ln for ln in md_out.splitlines() if ln.startswith("#")]
        self.assertEqual(heading_lines[0], "# Context Pack: Query ## Fake")
        self.assertNotIn("# Injected Heading", md_out.splitlines())
        self.assertNotIn("# Hack", md_out.splitlines())
        con.close()


class TestCouncilAndLineageAudit(unittest.TestCase):
    def test_empty_db_zero_tables(self) -> None:
        con = sqlite3.connect(":memory:")
        comp = CouncilComparator(con)
        self.assertEqual(comp.find_parallel_sessions(), [])
        cmp_res = comp.compare(["c1", "c2"])
        self.assertEqual(cmp_res["consensus"], [])
        self.assertEqual(cmp_res["distinct_platforms"], [])
        self.assertEqual(cmp_res["answer_similarity"], 0.0)
        self.assertEqual(cmp_res["summary"]["answer_similarity"], 0.0)

        engine = ConceptLineageEngine(con)
        tl = engine.build_timeline("sqlite")
        self.assertEqual(tl["mention_count"], 0)
        self.assertEqual(tl["window_count"], 0)
        self.assertEqual(tl["eras"], [])
        self.assertEqual(tl["inflection_points"], [])
        con.close()

    def test_single_platform_db_and_prefix_collision(self) -> None:
        con = _make_full_schema_db()
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs) VALUES (?, ?, ?, ?, ?, ?)",
            ("shared12_chat_a", "gemini", "Python FastAPI caching", "2026-01-01T10:00:00Z", "2026-01-01T10:05:00Z", 2),
        )
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs) VALUES (?, ?, ?, ?, ?, ?)",
            ("shared12_chat_b", "gemini", "Python FastAPI caching", "2026-01-01T11:00:00Z", "2026-01-01T11:05:00Z", 2),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, text, ts) VALUES (?, ?, ?, ?, ?)",
            ("shared12_chat_a", 0, "assistant", "I recommend using Redis and FastAPI for caching.", "2026-01-01T10:01:00Z"),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, text, ts) VALUES (?, ?, ?, ?, ?)",
            ("shared12_chat_b", 0, "assistant", "Prefer Redis with FastAPI and SQLite.", "2026-01-01T11:01:00Z"),
        )
        con.commit()

        comp = CouncilComparator(con)
        self.assertEqual(comp.find_parallel_sessions(), [])
        res = comp.compare(["shared12_chat_a", "shared12_chat_b"])
        self.assertFalse(res["is_multi_platform"])
        self.assertEqual(len(res["sources"]), 2)
        consensus_ents = {c["entity"].lower() for c in res["consensus"]}
        self.assertIn("fastapi", consensus_ents)
        con.close()

    def test_missing_timestamps_and_lineage_0_to_2_chats(self) -> None:
        con = _make_full_schema_db()
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs) VALUES (?, ?, ?, NULL, NULL, 1)",
            ("c1", "claude", "No timestamp chat 1"),
        )
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs) VALUES (?, ?, ?, NULL, NULL, 1)",
            ("c2", "gemini", "No timestamp chat 2"),
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, text, ts) VALUES (?, ?, ?, ?, NULL)",
            ("c1", 0, "user", compress_text("quantum")),  # only search term -> empty context centroid
        )
        con.execute(
            "INSERT INTO messages (chat_id, idx, role, text, ts) VALUES (?, ?, ?, ?, NULL)",
            ("c2", 0, "user", compress_text("quantum")),  # only search term -> empty context centroid
        )
        con.commit()

        comp = CouncilComparator(con)
        self.assertEqual(comp.find_parallel_sessions(), [])

        engine = ConceptLineageEngine(con)
        # 0 mentions
        tl0 = engine.build_timeline("nonexistent_term")
        self.assertEqual(tl0["mention_count"], 0)
        self.assertEqual(tl0["eras"], [])

        # 2 mentions with window_size=1 and empty context centroids -> drift must be 0.0, no bogus inflection
        tl2 = engine.build_timeline("quantum", window_size=1)
        self.assertEqual(tl2["mention_count"], 2)
        self.assertEqual(tl2["window_count"], 2)
        self.assertEqual(tl2["window_drifts"], [0.0, 0.0])
        self.assertEqual(tl2["inflection_points"], [])
        self.assertEqual(len(tl2["eras"]), 1)

        # 1 mention with compressed canvas BLOB
        con.execute(
            "INSERT INTO canvases (id, chat_id, title, content, type, updated) VALUES (?, ?, ?, ?, ?, ?)",
            ("cv_blob", "c1", "Photon Notes", compress_text("Exploring photon entanglement optics."), "markdown", "2026-02-01T00:00:00Z"),
        )
        con.commit()
        tl1 = engine.build_timeline("photon", window_size=3)
        self.assertEqual(tl1["mention_count"], 1)
        self.assertEqual(len(tl1["linked_canvases"]), 1)
        con.close()


class TestPromptDnaTelemetryAudit(unittest.TestCase):
    def test_empty_db_and_single_day_burst_no_nan(self) -> None:
        empty_con = sqlite3.connect(":memory:")
        dna = PromptDNAExtractor(empty_con)
        self.assertEqual(dna.find_recurring_prompts(), [])

        tel = CognitiveTelemetryEngine(empty_con)
        seismo_empty = tel.compute_seismograph(days=14)
        self.assertEqual(seismo_empty["chats_count"], 0)
        self.assertEqual(seismo_empty["curiosity_spikes"], [])
        html_empty = tel.render_seismograph_html(seismo_empty)
        self.assertIn("Thought Seismograph", html_empty)
        empty_con.close()

        # Single-day burst (days=1 AND days=30 with 1 burst day)
        con = _make_full_schema_db()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%dT12:00:00Z")
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs) VALUES (?, ?, ?, ?, ?, ?)",
            ("burst1", "gemini", "Big Burst", today, today, 25),
        )
        for i in range(25):
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, text, ts) VALUES (?, ?, ?, ?, ?)",
                ("burst1", i, "user", f"Message number {i} in burst", today),
            )
        con.commit()

        tel2 = CognitiveTelemetryEngine(con)
        for d in (1, 30):
            res = tel2.compute_seismograph(days=d)
            for k in ("mean_daily_signal", "median_daily_signal", "mad_daily_signal", "spike_threshold"):
                self.assertTrue(math.isfinite(res[k]), f"{k} not finite for days={d}")
            for entry in res["daily_series"]:
                self.assertTrue(math.isfinite(entry["modified_z_score"]))
            for sp in res["curiosity_spikes"]:
                self.assertTrue(math.isfinite(sp["z_score"]))
                self.assertTrue(math.isfinite(sp["modified_z_score"]))
            rendered = tel2.render_seismograph_html(res)
            self.assertNotIn("nan", rendered.lower())
        con.close()

    def test_compressed_messages_and_antigravity_noise_filtering(self) -> None:
        con = _make_full_schema_db()
        ts = "2026-01-10T10:00:00Z"
        for i, topic in enumerate(("PostgreSQL indexing", "Redis clustering", "SQLite vacuuming")):
            cid = f"real_{i}"
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs) VALUES (?, ?, ?, ?, ?, ?)",
                (cid, "claude", f"Perf {i}", ts, ts, 1),
            )
            prompt = f"Review this production architecture for {topic} and list three concrete latency bottlenecks."
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, text, ts) VALUES (?, ?, ?, ?, ?)",
                (cid, 0, "user", compress_text(prompt), ts),
            )

        # Repeated Antigravity / agent log noise that should be filtered out
        for i in range(4):
            cid = f"noise_{i}"
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs) VALUES (?, ?, ?, ?, ?, ?)",
                (cid, "antigravity", f"Agent run {i}", ts, ts, 1),
            )
            noisy = f"Subagent completed task #{i} and logged successfully back to parent agent heartbeat check."
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, text, ts) VALUES (?, ?, ?, ?, ?)",
                (cid, 0, "user", compress_text(noisy), ts),
            )
        con.commit()

        templates = PromptDNAExtractor(con).find_recurring_prompts(min_occurrences=2, min_sim=0.6)
        self.assertEqual(len(templates), 1)
        self.assertIn("latency bottlenecks", templates[0]["template_text"])
        self.assertEqual(templates[0]["occurrences"], 3)
        self.assertNotIn("parent agent", templates[0]["template_text"].lower())
        con.close()


class TestEnvDoctorAudit(unittest.TestCase):
    def test_run_doctor_fresh_minimal_env_and_counts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "data" / "chats.sqlite"

            # Simulate minimal headless env where Path.home() raises RuntimeError
            with mock.patch.object(Path, "home", side_effect=RuntimeError("no home")):
                report = run_doctor(db_path=db_path, root_dir=root)

            self.assertFalse(report["healthy"])
            self.assertIn("counts", report)
            counts = report["counts"]
            self.assertEqual(counts["error"], report["error_count"])
            self.assertEqual(counts["warning"], report["warning_count"])
            self.assertEqual(counts["warn"], report["warning_count"])
            self.assertEqual(counts["ok"], report["ok_count"])
            self.assertEqual(counts["total"], len(report["issues"]))
            self.assertGreaterEqual(counts["error"], 1)  # missing DB
            self.assertGreaterEqual(counts["warning"], 1)  # missing config.json

    def test_corrupt_binary_configs_do_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = root / "config.json"
            cfg.write_bytes(b"\xff\xfe\x00\x01corrupt")
            mcp_cfg = root / ".mcp.json"
            mcp_cfg.write_bytes(b"\x80\x81\x82not-utf8")

            probes = [
                ConfigSafetyProbe(cfg),
                McpClientProbe("TestClient", [mcp_cfg]),
            ]
            res = run_doctor(db_path=root / "none.sqlite", root_dir=root, probes=probes)
            self.assertFalse(res["healthy"])
            self.assertEqual(res["counts"]["error"], 2)
            self.assertEqual(res["counts"]["warning"], 0)

    def test_healthy_db_and_repair(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "data" / "chats.sqlite"
            db_path.parent.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(str(db_path))
            con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5(text);")
            con.execute("CREATE VIRTUAL TABLE memory_notes_fts USING fts5(text);")
            con.execute("CREATE VIRTUAL TABLE canvases_fts USING fts5(text);")
            con.commit()
            con.close()

            probes = [SQLiteHealthProbe(db_path), ConfigSafetyProbe(root / "config.json")]
            repaired = run_doctor(db_path=db_path, root_dir=root, fix=True, dry_run=False, probes=probes)
            self.assertTrue(repaired["healthy"])
            self.assertEqual(repaired["counts"]["error"], 0)
            self.assertEqual(repaired["counts"]["warning"], 0)
            self.assertGreaterEqual(repaired["counts"]["ok"], 4)
            self.assertTrue((root / "config.json").is_file())

    def test_project_rules_mirror_compressed_notes_and_claude_line_cap(self) -> None:
        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE memory_notes (id INTEGER PRIMARY KEY, title TEXT, content BLOB, tags TEXT, category TEXT, entity_key TEXT, status TEXT, workspace TEXT)"
        )
        compressed_body = compress_text("Always use WAL mode and atomic os.replace writes for local SQLite files." * 3)
        con.execute(
            "INSERT INTO memory_notes (title, content, tags, category, entity_key, status, workspace) VALUES (?, ?, ?, ?, ?, 'active', 'default')",
            ("WAL Rule", compressed_body, "sqlite", "decision", "wal-rule"),
        )
        for i in range(190):
            con.execute(
                "INSERT INTO memory_notes (title, content, tags, category, entity_key, status, workspace) VALUES (?, ?, ?, ?, ?, 'active', 'default')",
                (f"Rule {i}", f"Keep rule {i} concise.", "general", "fact", f"rule-{i}"),
            )
        con.commit()

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            claude_md = repo / "CLAUDE.md"
            handwritten = "\n".join(f"Handwritten line {i}" for i in range(50)) + "\n"
            claude_md.write_text(handwritten, encoding="utf-8")

            res = ProjectRulesMirror(con).sync_repo(repo, targets=["claude"])
            self.assertEqual(res["notes_synced"], 191)
            content = claude_md.read_text(encoding="utf-8")
            self.assertIn("Always use WAL mode and atomic os.replace writes", content)
            self.assertNotIn("Z6\x00\x01", content)
            self.assertLessEqual(len(content.splitlines()), ClaudeMdAdapter.max_lines)
        con.close()

    def test_config_safety_repair_preserves_raw_bytes_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "config.json"
            raw_corrupt = b"\xff\xfe\x00\x80corrupt-binary"
            cfg.write_bytes(raw_corrupt)
            probe = ConfigSafetyProbe(cfg)
            issues = probe.repair(dry_run=False)
            self.assertTrue(issues[0].fixed)
            backups = list(Path(td).glob("config.json.corrupt.*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), raw_corrupt)


class TestWorkspaceRouterAudit(unittest.TestCase):
    def test_path_traversal_weird_chars_and_reserved_names(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            router = WorkspaceRouter(root, root / "data" / "chats.sqlite")
            ws_root = router.workspaces_dir.resolve()

            for bad in ("..", "../", "../../etc/passwd", "/etc/passwd", "C:\\Windows\\System32", "foo\x00bar", "🔥/..\\.."):
                db_path = router.get_db_path(bad)
                resolved = db_path.resolve()
                self.assertTrue(
                    resolved == router.default_db_path or resolved.is_relative_to(ws_root),
                    f"Path escaped for {bad!r}: {resolved}",
                )

            self.assertEqual(router.slugify(".."), DEFAULT_WORKSPACE)
            self.assertEqual(router.slugify("con"), "ws-con")
            self.assertEqual(router.slugify("NUL"), "ws-nul")
            self.assertEqual(router.slugify("COM1"), "ws-com1")

    def test_symlink_escape_blocked_and_listing_safe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "app"
            outside = base / "outside"
            outside.mkdir(parents=True, exist_ok=True)
            (outside / "chats.sqlite").write_text("not a real db", encoding="utf-8")

            router = WorkspaceRouter(root, root / "data" / "chats.sqlite")
            good_db = router.get_db_path("alpha")
            con = sqlite3.connect(str(good_db))
            con.execute("CREATE TABLE chats (id TEXT PRIMARY KEY)")
            con.execute("INSERT INTO chats (id) VALUES ('c1')")
            con.commit()
            con.close()

            # Create a symlink workspace pointing outside workspaces_dir
            evil_link = router.workspaces_dir / "evil"
            os.symlink(outside, evil_link)

            with self.assertRaises(ValueError):
                router.get_db_path("evil")

            listed = router.list_workspaces()
            names = [w["workspace"] for w in listed]
            self.assertIn("default", names)
            self.assertIn("alpha", names)
            self.assertNotIn("evil", names)
            alpha_entry = next(w for w in listed if w["workspace"] == "alpha")
            self.assertEqual(alpha_entry["chat_count"], 1)

    def test_symlinked_workspaces_dir_db_pin_and_capture_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            outside = base / "outside"
            outside.mkdir(parents=True, exist_ok=True)

            # 1. Symlinked workspaces/ root blocked
            root1 = base / "app1"
            root1.mkdir()
            os.symlink(outside, root1 / "workspaces")
            router1 = WorkspaceRouter(root1, root1 / "data" / "chats.sqlite")
            with self.assertRaises(ValueError):
                router1.get_db_path("alpha")

            # 2. Symlinked chats.sqlite blocked
            root2 = base / "app2"
            (root2 / "workspaces" / "alpha").mkdir(parents=True)
            outside_db = outside / "evil.sqlite"
            outside_db.write_text("evil", encoding="utf-8")
            os.symlink(outside_db, root2 / "workspaces" / "alpha" / "chats.sqlite")
            router2 = WorkspaceRouter(root2, root2 / "data" / "chats.sqlite")
            with self.assertRaises(ValueError):
                router2.get_db_path("alpha")

            # 3. Invalid CHAT_CONTEXT_WORKSPACE pin rejected
            with mock.patch.dict(os.environ, {"CHAT_CONTEXT_WORKSPACE": "!!!"}):
                with self.assertRaises(ValueError):
                    WorkspaceRouter(root2, root2 / "data" / "chats.sqlite")

            # 4. set_capture_toggle & is_capture_enabled
            toggled = router2.set_capture_toggle("beta", False)
            self.assertFalse(toggled["capture_enabled"])
            self.assertFalse(router2.is_capture_enabled("beta"))
            router2.set_capture_toggle("beta", True)
            self.assertTrue(router2.is_capture_enabled("beta"))


if __name__ == "__main__":
    unittest.main()

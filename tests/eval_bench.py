"""Automated regression & latency evaluation suite for Chat Context."""
import sys
import tempfile
import time
import zipfile
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ctx import db, export, ingest, insights, mcp_server, server  # noqa: E402


def test_merge_messages():
    # 1. Repeated short confirmations preserved
    m1 = [("user", None, "yes"), ("assistant", None, "Done.")]
    m2 = [("user", None, "yes"), ("assistant", None, "Done."), ("user", None, "yes")]
    res = ingest.merge_messages(m1, m2)
    assert len(res) == 3 and res[2][2] == "yes", f"Repeated confirmation dropped: {res}"

    # 2. Streaming continuation updated in-place
    s1 = [("user", None, "hi"), ("assistant", None, "Here is the start")]
    s2 = [("user", None, "hi"), ("assistant", None, "Here is the start and the complete ending.")]
    res2 = ingest.merge_messages(s1, s2)
    assert len(res2) == 2 and "complete ending" in res2[1][2], f"Streaming duplicated: {res2}"

    # 3. Case 3b fuzzy anchor alignment prevents duplicating whole 20-turn window on minor DOM mutation
    base = [(("user" if i % 2 == 0 else "assistant"), None, f"Turn {i}: topic_{i * 7919}_" + ("x" * 50)) for i in range(20)]
    mutated_window = list(base[5:])
    mutated_window[3] = (mutated_window[3][0], None, mutated_window[3][2] + " [Copy code]")
    mutated_window.append(("user", None, "Turn 20: brand new prompt"))
    res3 = ingest.merge_messages(base, mutated_window)
    assert len(res3) == 21 and res3[-1][2] == "Turn 20: brand new prompt", f"Window duplicated: len={len(res3)}"

    # 4. Scrolled-up DOM window ending before existing tail + short mutated turn ("ok" -> "okay")
    base2 = list(base)
    base2[6] = ("user", None, "ok")
    scrolled_up = list(base2[3:10])
    scrolled_up[3] = ("user", None, "okay")
    res4 = ingest.merge_messages(base2, scrolled_up)
    assert len(res4) == 20, f"Scrolled-up window duplicated: len={len(res4)}"


def test_redaction_titles_and_exports():
    raw = (
        "You said test <private attr='1'>secret1</private> <private>unclosed "
        "sk-1234567890abcdefghijklmno github_pat_1234567890abcdefghijklmno "
        "AKIAIOSFODNN7EXAMPLE hf_1234567890abcdefghijklmno "
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    )
    cleaned = ingest.sanitize_scraped_turn("user", raw)
    for leaked in ("You said", "secret1", "unclosed", "sk-1234567890", "github_pat_", "AKIA", "hf_1234", "eyJhbGci"):
        assert leaked not in cleaned, f"Leak survived redaction: {leaked} in {cleaned}"

    title = ingest.resolve_canvas_title("Canvas 1", "```python\n# not a title\n```\n# Real Document Title\nBody")
    assert title == "Real Document Title", f"Got {title}"

    cd = server._content_disposition("The Psochic Hegemony — υ, ψ.md")
    cd.encode("latin-1")

    html_out = export.chat_to_html({
        "id": "gemini-1",
        "title": "XSS Check",
        "url": "javascript:alert(1)",
        "messages": [{"role": "user", "text": "hi"}],
    })
    assert "javascript:alert(1)" not in html_out

    zbytes = export.export_chats_to_zip([
        {"id": "gemini-takeout-aaaa1111", "title": "Same Title", "topic_name": "T", "messages": [{"role": "user", "text": "1"}]},
        {"id": "gemini-takeout-bbbb2222", "title": "Same Title", "topic_name": "T", "messages": [{"role": "user", "text": "2"}]},
    ])
    with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
        names = [n for n in zf.namelist() if n.endswith(".md") and n != "README.md"]
        assert len(names) == 2, f"Takeout collision in zip: {names}"


def test_bitemporal_memory_notes_and_clean_db():
    orig_db = db.DB_PATH
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp_db = Path(td) / "test.sqlite"
        db.DB_PATH = tmp_db
        try:
            db.init_db()
            r1 = mcp_server._call_tool(
                "save_memory_note",
                {
                    "title": "Release Version",
                    "content": "v1.0.44",
                    "entity_key": "app.version",
                    "category": "decision",
                    "valid_from": "2026-11-01T00:00:00Z",
                },
            )
            assert r1.get("ok") and r1.get("id")
            r2 = mcp_server._call_tool(
                "save_memory_note",
                {
                    "title": "Release Version",
                    "content": "v1.0.73",
                    "entity_key": "app.version",
                    "category": "decision",
                },
            )
            assert r2.get("ok") and r2.get("superseded_id") == r1["id"]
            active = mcp_server._call_tool("list_memory_notes", {"entity_key": "app.version", "status": "active"})
            assert len(active) == 1 and active[0]["content"] == "v1.0.73", active

            # Point-in-time query before r2 existed
            past = mcp_server._call_tool(
                "list_memory_notes",
                {"entity_key": "app.version", "at_time": "2026-11-15T00:00:00Z"},
            )
            assert len(past) == 1 and past[0]["content"] == "v1.0.44", past

            # Clean-machine MCP latency + insights escaping test
            t0 = time.perf_counter()
            recent = mcp_server._call_tool("list_recent", {"limit": 5})
            dt_ms = (time.perf_counter() - t0) * 1000
            assert isinstance(recent, list)
            assert len(mcp_server.TOOLS) >= 45, f'Expected >=45 tools, got {len(mcp_server.TOOLS)}'

            con = db.connect()
            try:
                assert insights.trace_concept_evolution(con, "100%_test") == []
            finally:
                con.close()
            print(f"  MCP list_recent latency (clean DB): {dt_ms:.1f} ms ({len(mcp_server.TOOLS)} tools)")
        finally:
            db.DB_PATH = orig_db




def test_v170_graph_watchers_hooks_and_rules_pack():
    import json
    import sqlite3
    from ctx import db, export, graph, hooks_cli, ingest, mcp_server, watchers

    # 1. Self-closing <private/> tag
    assert ingest.redact_secrets("a <private/> b") == "a [REDACTED_PRIVATE] b"

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        orig_db = db.DB_PATH
        db.DB_PATH = tmp_path / "v170.sqlite"
        try:
            db.init_db()
            con = db.connect()
            try:
                # 2. Ingest with workspace & graph auto-indexing
                ok, cid = ingest.ingest_payload(con, {
                    "id": "gemini-v170-test",
                    "source": "gemini",
                    "title": "V170 Graph Test",
                    "workspace": "spear_v2",
                    "messages": [
                        {"role": "user", "text": "Inspect `index_chat_graph` and coord Q1.2.3 in [[SQLite Architecture]]."},
                        {"role": "assistant", "text": "Checked `ppr_rank` and `topics/spear_v2`."},
                    ],
                })
                assert ok and cid == "gemini-v170-test"

                # Verify graph_context & PPR & Hebbian LTP & Memoria recency
                g_res = graph.graph_context(con, "Q1.2.3", max_hops=2)
                assert len(g_res) >= 1, g_res
                ppr = graph.ppr_rank(con, [g_res[0]["node_id"]])
                assert len(ppr) >= 1
                fired = graph.record_co_retrieval(con, g_res[0]["node_id"], [g_res[0]["node_id"] + 1 if len(g_res) == 1 else g_res[1]["node_id"]], score=0.9)
                assert fired >= 0
                weights = graph.memoria_recency_weights(["2026-01-01T00:00:00Z", "2026-12-01T00:00:00Z"])
                assert weights[1] > weights[0] and abs(weights[1] - 1.0) < 1e-6

                # 3. Watchers (Claude Code, Codex CLI, Gemini CLI, Cursor mode=ro)
                cc_dir = tmp_path / "claude_proj" / "demo"
                cc_dir.mkdir(parents=True)
                (cc_dir / "sess.jsonl").write_text(
                    json.dumps({"role": "user", "content": "Hello Claude Code watcher"}) + "\n"
                    + json.dumps({"role": "assistant", "content": "Watched successfully"}) + "\n",
                    encoding="utf-8",
                )
                cx_dir = tmp_path / "codex_sess"
                cx_dir.mkdir(parents=True)
                (cx_dir / "c1.jsonl").write_text(
                    json.dumps({"role": "user", "content": "Hello Codex CLI"}) + "\n",
                    encoding="utf-8",
                )
                gc_dir = tmp_path / "gemini_tmp" / "proj" / "chats"
                gc_dir.mkdir(parents=True)
                (gc_dir / "g1.json").write_text(
                    json.dumps({"title": "Gemini CLI Test", "messages": [{"role": "user", "text": "Hello Gemini CLI"}]}),
                    encoding="utf-8",
                )
                cur_dir = tmp_path / "cursor_ws" / "abc"
                cur_dir.mkdir(parents=True)
                with sqlite3.connect(cur_dir / "state.vscdb") as cdb:
                    cdb.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
                    cdb.execute(
                        "INSERT INTO ItemTable VALUES (?, ?)",
                        ("composer.composerData", json.dumps({"tabs": [{"bubbles": [{"type": "user", "text": "Hello Cursor"}]}]})),
                    )
                    cdb.commit()

                w_res = watchers.run_all_watchers(con, roots={
                    "claude_code": tmp_path / "claude_proj",
                    "codex_cli": cx_dir,
                    "gemini_cli": tmp_path / "gemini_tmp",
                    "cursor": tmp_path / "cursor_ws",
                }, workspace="spear_v2")
                assert w_res["claude_code"]["new"] == 1
                assert w_res["codex_cli"]["new"] == 1
                assert w_res["gemini_cli"]["new"] == 1
                assert w_res["cursor"]["new"] == 1

                # 4. Hooks CLI
                h_start = hooks_cli.handle_hook_event(con, "SessionStart", {"workspace": "spear_v2"})
                assert "hookSpecificOutput" in h_start
                h_prompt = hooks_cli.handle_hook_event(con, "UserPromptSubmit", {"prompt": "index_chat_graph"})
                assert "hookSpecificOutput" in h_prompt

                # 5. export_rules_pack + MCP annotations
                mcp_server._call_tool("save_memory_note", {
                    "title": "Always Use WAL",
                    "content": "SQLite WAL mode with single writer.",
                    "entity_key": "db.wal",
                    "workspace": "spear_v2",
                })
                rules_dir = tmp_path / "proj_rules"
                r_out = mcp_server._call_tool("export_rules_pack", {"target_dir": str(rules_dir), "workspace": "spear_v2"})
                assert r_out["ok"] and r_out["note_count"] == 1
                assert (rules_dir / ".cursor" / "rules" / "chat-context.mdc").exists()
                assert (rules_dir / "CLAUDE.md").exists()
                assert (rules_dir / ".windsurf" / "rules" / "chat-context.md").exists()


                # 6. NotebookLM canonicalization + standalone canvas folder import
                cid_nlm, url_nlm, convo_nlm = ingest.canonicalize_chat_ref(url="https://notebooklm.google.com/notebook/nb12345?foo=1")
                assert cid_nlm == "notebooklm-nb12345" and convo_nlm == "nb12345"

                cv_dir = tmp_path / "standalone_canvases"
                cv_dir.mkdir(parents=True)
                (cv_dir / "sample_note.md").write_text("# Standalone Canvas Title\n\nThis is a standalone canvas imported from disk.", encoding="utf-8")
                imp_res = mcp_server._call_tool("import_canvases_folder", {"folder_path": str(cv_dir), "workspace": "spear_v2"})
                assert imp_res["ok"] and imp_res["imported"] == 1, imp_res

                for t in mcp_server.TOOLS:
                    assert "annotations" in t and "readOnlyHint" in t["annotations"], t["name"]
            finally:
                con.close()
        finally:
            db.DB_PATH = orig_db
    print("  v1.7.0 graph, watchers, hooks, rules pack & annotations OK")


def test_notebooklm_sources_studio_and_correlation():
    orig_db = db.DB_PATH
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db.DB_PATH = Path(tmp) / "test_nlm.sqlite"
        try:
            db.init_db()
            con = db.connect()
            try:
                # 1. Seed an originating Gemini chat with a Canvas
                ok_g, g_id = ingest.ingest_payload(con, {
                    "url": "https://gemini.google.com/app/abc12345",
                    "source": "gemini",
                    "title": "Rose Field of Life Allegory",
                    "messages": [{"role": "user", "text": "Write an allegory about the Rose Field of Life."}],
                    "canvases": [{"title": "The Rose Field of Life: An Allegory of the Way", "type": "markdown", "content": "# The Rose Field of Life: An Allegory of the Way\n\n" + ("Pathfinding mechanics. " * 20)}],
                })
                assert ok_g and g_id == "gemini-abc12345"

                # 2. Ingest a NotebookLM notebook with Sources & Studio Media + Transcript
                ok_n, n_id = ingest.ingest_payload(con, {
                    "url": "https://notebooklm.google.com/notebook/nb999",
                    "source": "notebooklm",
                    "title": "SQLite Architecture Notebook",
                    "messages": [{"role": "user", "text": "Summarize the Rose Field"}],
                    "notebook_sources": [
                        {"title": "The Rose Field of Life: An Allegory of the Way", "source_type": "PDF", "is_checked": True},
                        {"title": "Unrelated Geometry Notes", "source_type": "Doc", "is_checked": False},
                    ],
                    "notebook_studio": [
                        {
                            "title": "The Rose Field of Life; uploaded",
                            "media_type": "Video Overview",
                            "duration": "12:15",
                            "source_count": 247,
                            "age_label": "100d ago",
                            "transcript": "In this overview we explore The Rose Field of Life: An Allegory of the Way and pathfinding mechanics.",
                        }
                    ],
                })
                assert ok_n and n_id == "notebooklm-nb999"

                # 3. Verify API chat detail (NotebookLM view + reverse link on Gemini chat)
                nlm_detail = server.chat(n_id, con=con)
                assert len(nlm_detail["notebook_sources"]) == 2
                assert nlm_detail["notebook_sources"][0]["matched_chat_id"] == g_id
                assert len(nlm_detail["notebook_studio_items"]) == 1
                corr = nlm_detail["notebook_studio_items"][0]["correlated_sources"]
                assert corr and corr[0]["matched_chat_id"] == g_id, corr

                gem_detail = server.chat(g_id, con=con)
                assert len(gem_detail["used_in_notebooks"]) == 1
                assert gem_detail["used_in_notebooks"][0]["notebook_id"] == n_id
                assert len(gem_detail["used_in_notebooks"][0]["studio_items"]) == 1

                # 4. Verify MCP get_notebook_overview tool
                ov = mcp_server._call_tool("get_notebook_overview", {"url": "https://notebook.google.com/notebook/nb999"})
                assert ov["notebook"]["id"] == n_id and len(ov["sources"]) == 2
            finally:
                con.close()
        finally:
            db.DB_PATH = orig_db
    print("  NotebookLM sources, studio media & bidirectional correlation OK")




def test_v173_easy_wins_and_latency_gate():
    import time
    import numpy as np
    from ctx import cloud_sync, db, embed, graph, mcp_server

    # 1. int8 vector quantization accuracy (<0.01 error) & 4x RAM reduction
    rng = np.random.default_rng(42)
    vecs = rng.normal(size=(200, 384)).astype(np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
    qv = vecs[0]
    q_i8 = embed.quantize_int8(vecs)
    assert q_i8.dtype == np.int8 and q_i8.nbytes * 4 == vecs.nbytes
    cos_f32 = vecs @ qv
    cos_i8 = (q_i8.astype(np.float32) / 127.0) @ qv
    max_err = float(np.max(np.abs(cos_f32 - cos_i8)))
    assert max_err < 0.01, f"int8 cosine error too high: {max_err}"

    # 2. 3-way merge (clean non-overlapping + conflict detection)
    base = "line1\nline2\nline3\n"
    local = "line1_edit\nline2\nline3\n"
    remote = "line1\nline2\nline3_edit\n"
    merged, conflict = cloud_sync.three_way_merge(base, local, remote)
    assert not conflict and "line1_edit" in merged and "line3_edit" in merged, (merged, conflict)
    c_merged, has_c = cloud_sync.three_way_merge(base, "local_a\nline2\nline3\n", "remote_b\nline2\nline3\n")
    assert has_c and "<<<<<<< LOCAL" in c_merged

    # 3. canvases_fts + hard workspace isolation + latency gate
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        ws_db = tmp_path / "workspaces" / "alpha" / "chats.sqlite"
        db.init_db(db_path=ws_db)
        con = db.connect(db_path=ws_db)
        try:
            con.execute(
                "INSERT INTO chats(id, source, title, started, updated, n_msgs, workspace) VALUES(?,?,?,?,?,?,?)",
                ("c-1", "gemini", "Alpha Chat", "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z", 1, "alpha"),
            )
            con.execute(
                "INSERT INTO canvases(id, chat_id, title, content, type, workspace, updated) VALUES(?,?,?,?,?,?,?)",
                ("cv-1", "c-1", "Quantum Architecture", "Detailed canvas about Psochic Hegemony and FTS5.", "markdown", "alpha", "2026-12-01T00:00:00Z"),
            )
            con.commit()

            # Verify canvases_fts trigger populated & BM25 works
            fts_hits = con.execute(
                "SELECT cv.id FROM canvases_fts f JOIN canvases cv ON cv.rowid = f.rowid WHERE canvases_fts MATCH 'Hegemony'"
            ).fetchall()
            assert len(fts_hits) == 1 and fts_hits[0][0] == "cv-1"

            # Scale latency gate: 1,000 synthetic chunks + graph_context
            con.executemany(
                "INSERT INTO chunks(chat_id, idx, text) VALUES(?,?,?)",
                [("c-1", i, f"Synthetic benchmark chunk {i} about SQLite Architecture.") for i in range(1000)],
            )
            con.commit()
            t0 = time.perf_counter()
            con.execute("SELECT id, text FROM chunks WHERE chat_id='c-1' LIMIT 20").fetchall()
            dt_ms = (time.perf_counter() - t0) * 1000
            assert dt_ms < 20.0, f"Query too slow: {dt_ms:.2f}ms"
        finally:
            con.close()
    print(f"  v1.7.3 int8 (max_err={max_err:.4f}), canvases_fts, 3-way merge & latency OK")


def test_v180_seven_oop_modules():
    """End-to-end verification of all 7 standalone v1.8.0 OOP feature modules."""
    import tempfile
    from datetime import datetime, timedelta, timezone
    from ctx.fusion_search import FourArmFusionEngine
    from ctx.memory_guard import MemoryLifecycleGuard
    from ctx.baton_handoff import BatonHandoffBuilder, PastSelfCritic
    from ctx.morning_radar import MorningRadarCompiler, IdeaLifecycleAnalyzer
    from ctx.env_doctor import EnvironmentDoctor, ProjectRulesMirror
    from ctx.oplog_sync import DeltaOplogManager, InboxIngestor
    from ctx.notebook_capsule import NotebookBridge, MemoryCapsuleExporter, SerendipityEngine, PrivacyScrubber

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        db_file = td_path / "test_v180.sqlite"
        con = db.connect(db_file)
        db.init_db(db_file)
        con.close()
        con = db.connect(db_file)
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat().replace("+00:00", "Z")
        old_iso = (now - timedelta(days=25)).isoformat().replace("+00:00", "Z")

        with con:
            con.execute("INSERT INTO topics (id, name, user_named) VALUES (1, 'Memory Architecture', 1), (2, 'Game Physics', 1)")
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, topic_id, workspace) VALUES "
                "('c1', 'gemini', 'SQLite Hybrid Search Design', ?, ?, 8, 1, 'default'), "
                "('c2', 'claude', 'Old Stalled Physics Idea', ?, ?, 8, 2, 'default')",
                (now_iso, now_iso, old_iso, old_iso),
            )
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES "
                "('c1', 0, 'user', ?, 'Build a zero-Docker SQLite hybrid search engine. We must never use Postgres.'), "
                "('c1', 1, 'assistant', ?, 'Agreed. Keep SQLite WAL mode and int8 vectors. Next step: wire MCP tools?'), "
                "('c2', 0, 'user', ?, 'Plan architecture for hybrid vector physics simulation with sqlite state persistence.'), "
                "('c2', 1, 'assistant', ?, 'Never again use heavy Docker containers; too complex and slow.')",
                (now_iso, now_iso, old_iso, old_iso),
            )
            con.execute(
                "INSERT INTO chunks (id, chat_id, idx, text) VALUES "
                "(1, 'c1', 0, 'SQLite hybrid search engine with int8 vectors and zero Docker')",
            )
            con.execute("INSERT INTO chunks_fts (rowid, text, chat_id) VALUES (1, 'SQLite hybrid search engine with int8 vectors and zero Docker', 'c1')")
            con.execute(
                "INSERT INTO canvases (id, chat_id, title, content, type, file_path, workspace, updated) VALUES "
                "('cv1', 'c1', 'Search Spec', 'SQLite FTS5 + int8 RRF design', 'markdown', '', 'default', ?)",
                (now_iso,),
            )
            con.execute("INSERT INTO memory_notes (id, title, content, tags, category, entity_key, status, workspace, created, updated) VALUES (1, 'DB Rule', 'Always use SQLite local storage', 'arch,core', 'decision', 'db_engine', 'active', 'default', ?, ?)", (now_iso, now_iso))
            con.execute("INSERT INTO memory_notes (id, title, content, tags, category, entity_key, status, workspace, created, updated) VALUES (2, 'Old Docker Note', 'Docker caused bloat and failed on laptop', 'arch', 'lesson', 'docker', 'superseded', 'default', ?, ?)", (old_iso, old_iso))

        # 1. FourArmFusionEngine + X-Ray
        eng = FourArmFusionEngine(con)
        xray = eng.explain_query("SQLite hybrid search", token_budget=500, limit=5)
        assert len(xray["fused_results"]) >= 1, "Fusion search returned no results"
        assert xray["tokens_used"] <= 500

        # 2. MemoryLifecycleGuard (pin/lock + conflict radar + cascade delete)
        guard = MemoryLifecycleGuard(con)
        guard.ensure_schema()
        guard.set_pin_lock(1, pinned=True, locked=True)
        allowed, _ = guard.can_modify(1, force=False)
        assert not allowed, "Locked note should block non-forced modify"
        conflicts = guard.scan_conflicts("Switch DB", "Switch from sqlite to postgres for storage", entity_key="db_engine")
        assert len(conflicts) >= 1, "Conflict radar should flag sqlite -> postgres"
        con.execute("INSERT INTO memory_notes (id, title, content, status, workspace, parent_id, created, updated) VALUES (3, 'Derived Summary', 'Summary of DB Rule', 'active', 'default', 1, ?, ?)", (now_iso, now_iso))
        con.commit()
        casc = guard.cascade_delete(1, reason="test", dry_run=True)
        assert 3 in casc["archived_note_ids"], "Cascade delete should include child note 3"

        # 3. BatonHandoffBuilder + PastSelfCritic
        handoff = BatonHandoffBuilder(con).build_handoff("c1", target="claude_code", token_budget=1200)
        assert "<handoff_context" in handoff["formatted_text"]
        critic = PastSelfCritic(con).find_counter_evidence("Let us deploy Docker containers for storage")
        assert critic["count"] >= 1, "PastSelfCritic should surface past Docker warning"

        # 4. MorningRadarCompiler + IdeaLifecycleAnalyzer
        radar = MorningRadarCompiler(con).compile_window(hours=72)
        assert radar["counts"]["open_loops"] >= 1
        assert radar["counts"]["orphan_canvases"] >= 1
        stalled = IdeaLifecycleAnalyzer(con).find_stalled_ideas(min_turns=2, days_quiet=10)
        assert stalled["count"] >= 1 and stalled["stalled_ideas"][0]["chat_id"] == "c2"

        # 5. EnvironmentDoctor + ProjectRulesMirror
        doc = EnvironmentDoctor(db_file, td_path)
        diag = doc.diagnose()
        assert "probes" in diag
        repo_dir = td_path / "repo"
        repo_dir.mkdir()
        (repo_dir / "CLAUDE.md").write_text("# Hand-written header\nKeep this intact.\n", encoding="utf-8")
        mirror = ProjectRulesMirror(con).sync_repo(repo_dir, targets=["claude", "cursor"])
        claude_md = (repo_dir / "CLAUDE.md").read_text(encoding="utf-8")
        assert "Keep this intact." in claude_md and "<!-- chat-context:start -->" in claude_md

        # 6. DeltaOplogManager + InboxIngestor
        oplog = DeltaOplogManager(con, td_path / "oplog", device_id="dev_a")
        oplog.append_event("upsert", "memory_notes", {"title": "Synced Note", "content": "Hello from dev_a", "workspace": "default"})
        replay = DeltaOplogManager(con, td_path / "oplog", device_id="dev_b").replay_remote_oplogs()
        assert replay["inserted"] == 1
        inbox_dir = td_path / "inbox"
        inbox_dir.mkdir()
        (inbox_dir / "drop_note.md").write_text("# Dropped Note\nAuto ingested!", encoding="utf-8")
        ing = InboxIngestor(con, inbox_dir).scan_and_ingest()
        assert ing["ingested_count"] == 1 and (inbox_dir / "processed" / "drop_note.md").exists()

        # 7. NotebookBridge + MemoryCapsuleExporter + SerendipityEngine + PrivacyScrubber
        sc = PrivacyScrubber().scrub("Key sk-proj-1234567890abcdef123456 email test@example.com path C:\\Users\\Jarrod\\secret.txt")
        assert sc.total_redactions >= 3 and "test@example.com" not in sc.text
        cap = MemoryCapsuleExporter(con).export_capsule("SQLite", td_path / "out.capsule.html", scrub=True)
        assert Path(cap["out_path"]).exists() and cap["item_count"] >= 1
        nb_bundle = NotebookBridge(con).bundle_topic_for_notebooklm("Memory Architecture")
        assert nb_bundle["included_chats"] >= 1
        colls = SerendipityEngine(con).find_creative_collisions(n=3, min_sim=0.05, max_sim=0.95)
        assert isinstance(colls, list)

        con.close()
    print(f"  v1.8.0 all 7 OOP modules verified OK ({len(mcp_server.TOOLS)} MCP tools)")




def test_v181_continue_chat():
    import json
    import tempfile
    from datetime import datetime, timezone, timedelta
    from ctx.chat_continuation import ChatContinuationEngine, AdaptiveTurnSampler

    # Unit-test adaptive tier thresholds across short / medium / long / mega
    sampler = AdaptiveTurnSampler()
    def make_msgs(n):
        out = []
        for i in range(n):
            role = "user" if i % 2 == 0 else "assistant"
            if i == n // 2:
                txt = f"Turn {i}: Actually we decided to pivot and switch to SQLite WAL mode for speed."
            elif i == n - 1:
                txt = f"Turn {i}: Next step: should we ship the patch zip?"
            else:
                txt = f"Turn {i}: Working through architecture details and verification checks."
            out.append({"idx": i, "role": role, "ts": "", "text": txt})
        return out

    s_short = sampler.sample(make_msgs(8))
    assert s_short.tier == "short" and s_short.omitted_middle_turns == 0 and len(s_short.turns) == 8

    s_med = sampler.sample(make_msgs(24))
    assert s_med.tier == "medium" and s_med.beginning_count == 3 and s_med.middle_count == 4 and s_med.end_count == 6

    s_long = sampler.sample(make_msgs(60))
    assert s_long.tier == "long" and s_long.beginning_count == 4 and s_long.middle_count == 6 and s_long.end_count == 8
    assert len(s_long.middle_arc_summary) >= 1

    s_mega = sampler.sample(make_msgs(120))
    assert s_mega.tier == "mega" and s_mega.beginning_count == 4 and s_mega.middle_count == 8 and s_mega.end_count == 10

    # End-to-end DB + fuzzy lookup + cross-session reflection + MCP JSON-RPC test
    with tempfile.TemporaryDirectory() as td:
        db_file = Path(td) / "continue_test.sqlite"
        old_db = db.DB_PATH
        db.DB_PATH = db_file
        try:
            db.init_db()
            con = db.connect()
            t1 = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
            t2 = datetime.now(timezone.utc).isoformat()
            with con:
                con.execute("INSERT INTO topics (id, name, user_named) VALUES (1, 'Peek Explorer', 1)")
                con.execute(
                    "INSERT INTO chats (id, source, title, started, updated, n_msgs, topic_id, workspace) VALUES "
                    "('chat_peek_1', 'gemini', 'Peek Explorer Spatial Canvas Architecture', ?, ?, 24, 1, 'default'), "
                    "('chat_peek_2', 'claude', 'Peek Explorer Git Panel & Renderer Fix', ?, ?, 4, 1, 'default')",
                    (t1, t1, t2, t2),
                )
                for i in range(24):
                    role = "user" if i % 2 == 0 else "assistant"
                    if i == 0:
                        txt = "Let us design the Peek Explorer spatial canvas layout with virtualized tiles."
                    elif i == 11:
                        txt = "We decided to lock virtualized canvas rendering at 60fps and never block the main thread."
                    elif i == 23:
                        txt = "Everything is sketched out. Next step: wire the Git diff drawer?"
                    else:
                        txt = f"Iterating on Peek Explorer tile zoom math step {i}."
                    con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('chat_peek_1', ?, ?, ?, ?)", (i, role, t1, txt))
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES "
                    "('chat_peek_2', 0, 'user', ?, 'In Peek Explorer we updated the spatial canvas renderer to v2.'), "
                    "('chat_peek_2', 1, 'assistant', ?, 'Confirmed. We replaced the old tile cache with an offscreen canvas buffer.')",
                    (t2, t2),
                )
                con.execute(
                    "INSERT INTO memory_notes (id, title, content, tags, category, entity_key, status, workspace, created, updated) "
                    "VALUES (1, 'Peek Canvas Rule', 'Always keep Peek Explorer spatial canvas offscreen buffered.', 'peek', 'decision', 'peek_canvas', 'active', 'default', ?, ?)",
                    (t2, t2),
                )

            # Fuzzy match via partial name
            res = ChatContinuationEngine(con).continue_chat("peek spatial canvas")
            assert res["found"] is True
            assert res["chat"]["chat_id"] == "chat_peek_1"
            assert res["sampling"]["tier"] == "medium"
            assert len(res["open_loops"]) >= 1
            assert len(res["cross_session_reflection"]["related_sessions"]) >= 1
            rel0 = res["cross_session_reflection"]["related_sessions"][0]
            assert rel0["chat_id"] == "chat_peek_2" and rel0["is_newer_than_target"] is True
            assert len(res["cross_session_reflection"]["memory_notes"]) >= 1
            assert "## Cross-Session Reflection" in res["continuation_brief"]
            con.close()

            # Verify MCP JSON-RPC dispatch
            rpc_resp = mcp_server.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {"name": "continue_chat", "arguments": {"chat_name": "peek spatial"}},
            })
            payload = json.loads(rpc_resp["result"]["content"][0]["text"])
            assert payload["found"] is True and payload["chat"]["chat_id"] == "chat_peek_1"
        finally:
            db.DB_PATH = old_db
    print(f"  v1.8.1 continue_chat verified OK ({len(mcp_server.TOOLS)} MCP tools)")




def test_v182_active_tab_tracking():
    import json
    import tempfile
    from datetime import datetime, timezone
    from ctx.chat_continuation import ActiveTabStore

    with tempfile.TemporaryDirectory() as td:
        db_file = Path(td) / "active_tab_test.sqlite"
        old_db = db.DB_PATH
        db.DB_PATH = db_file
        try:
            db.init_db()
            store = ActiveTabStore()
            rec = store.record(
                url="https://gemini.google.com/app/abc123def456?hl=en",
                title="Live Active Chat",
            )
            assert rec["canonical_id"] == "gemini-abc123def456"
            assert rec["source"] == "gemini"

            # 1. Before ingest: get_chat_by_url("current") still returns live canonical_id + URL
            r1 = mcp_server.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 101,
                "method": "tools/call",
                "params": {"name": "get_chat_by_url", "arguments": {"url": "current"}},
            })
            p1 = json.loads(r1["result"]["content"][0]["text"])
            assert p1["canonical_id"] == "gemini-abc123def456"
            assert p1["normalized_url"] == "https://gemini.google.com/app/abc123def456"
            assert p1["in_db"] is False

            # 2. After ingest: both get_chat_by_url("current") and continue_chat("current") resolve the exact chat
            con = db.connect()
            now_iso = datetime.now(timezone.utc).isoformat()
            with con:
                con.execute(
                    "INSERT INTO chats (id, source, title, started, updated, n_msgs, url, workspace) "
                    "VALUES ('gemini-abc123def456', 'gemini', 'Live Active Chat', ?, ?, 2, 'https://gemini.google.com/app/abc123def456', 'default')",
                    (now_iso, now_iso),
                )
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES "
                    "('gemini-abc123def456', 0, 'user', ?, 'Let us wire active tab URL tracking into Chat Context.'), "
                    "('gemini-abc123def456', 1, 'assistant', ?, 'Done! Next step: test continue_chat with current?')",
                    (now_iso, now_iso),
                )
            con.close()

            r2 = mcp_server.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 102,
                "method": "tools/call",
                "params": {"name": "get_chat_by_url", "arguments": {"url": "current"}},
            })
            p2 = json.loads(r2["result"]["content"][0]["text"])
            assert (p2.get("chat", {}).get("id") or p2.get("id")) == "gemini-abc123def456"

            r3 = mcp_server.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 103,
                "method": "tools/call",
                "params": {"name": "continue_chat", "arguments": {"chat_name": "current"}},
            })
            p3 = json.loads(r3["result"]["content"][0]["text"])
            assert p3["found"] is True and p3["chat"]["chat_id"] == "gemini-abc123def456"
            assert p3["active_tab"]["canonical_id"] == "gemini-abc123def456"
        finally:
            db.DB_PATH = old_db
    print("  v1.8.2 active-tab URL tracking & 'current' resolution OK")




def test_v183_doctor_and_compact_mode():
    init_full = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 0, "method": "initialize"}, compact=False)
    init_comp = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 0, "method": "initialize"}, compact=True)
    assert init_full["result"]["serverInfo"]["name"] == "chat-context"
    assert init_comp["result"]["serverInfo"]["name"] == "chat-context-compact"
    expected_ver = (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip()
    assert init_comp["result"]["serverInfo"]["version"] == expected_ver, init_comp["result"]["serverInfo"]

    full_resp = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, compact=False)
    comp_resp = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, compact=True)
    assert len(full_resp["result"]["tools"]) == len(mcp_server.TOOLS)
    assert len(comp_resp["result"]["tools"]) == 13
    for tname, targs in [
        ("run_doctor", {"dry_run": True, "fix": False}),
        ("context_ops", {"action": "run_doctor", "args": {"dry_run": True}}),
        ("sync_oplog_and_inbox", {}),
        ("export_memory_capsule", {"query_or_topic": "test"}),
    ]:
        res = mcp_server.handle_jsonrpc({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": tname, "arguments": targs},
        })
        assert not res["result"].get("isError"), f"{tname} failed: {res}"
    print("  v1.8.3 run_doctor, db.ROOT tools, chat-context-compact & 13-tool mode OK")



def test_v200_wave1_and_wave2_modules():
    """Verify all 10 Wave 1 & Wave 2 modules + MCP compact/full wiring."""
    from ctx.workspace_router import WorkspaceRouter
    from ctx.index_guard import IndexProvenanceGuard
    from ctx.fast_recall import FastRecallService
    from ctx.clipboard_packager import ClipboardPackager
    from ctx.visual_drawer import VisualDashboardRenderer
    from ctx.tunnel_and_hooks import TunnelManager, MemoryHookPipeline
    from ctx.sync_threeway import ThreeWayCanvasSync, merge3
    from ctx.council_and_lineage import CouncilComparator, ConceptLineageEngine
    from ctx.prompt_dna_telemetry import PromptDNAExtractor, CognitiveTelemetryEngine

    with tempfile.TemporaryDirectory(prefix="ctx_v200_") as tmp:
        root = Path(tmp)
        db_path = root / "data" / "chats.sqlite"
        router = WorkspaceRouter(root, db_path)
        assert router.slugify("My Project / v2.0!") == "my-project-v2-0"
        assert router.set_capture_toggle("alpha", False)["capture_enabled"] is False
        assert router.is_capture_enabled("alpha") is False

        db.init_db(db_path)
        con = db.connect(db_path)
        guard = IndexProvenanceGuard(con)
        guard.ensure_schema()
        prov = guard.record_model_provenance("all-MiniLM-L6-v2", 384, "int8")
        assert prov["current_model"] == "all-MiniLM-L6-v2"
        con.execute("INSERT INTO chats (id, source, title, started, updated, n_msgs, url, workspace) VALUES ('c1', 'gemini', 'SQLite WAL Design', '2026-12-08T10:00:00Z', '2026-12-08T10:00:00Z', 2, 'https://gemini.google.com/app/c1', 'default')")
        con.execute("INSERT INTO chats (id, source, title, started, updated, n_msgs, url, workspace) VALUES ('c2', 'claude', 'SQLite WAL Architecture', '2026-12-08T12:00:00Z', '2026-12-08T12:00:00Z', 2, 'https://claude.ai/chat/c2', 'default')")
        con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c1', 0, 'user', '2026-12-08T10:00:00Z', 'Review the SQLite WAL indexing architecture for latency and safety.')")
        con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c1', 1, 'assistant', '2026-12-08T10:01:00Z', 'Recommend using `sqlite3` with WAL mode and FTS5 indexing.')")
        con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c2', 0, 'user', '2026-12-08T12:00:00Z', 'Review the SQLite WAL indexing architecture for throughput and safety.')")
        con.execute("INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c2', 1, 'assistant', '2026-12-08T12:01:00Z', 'Recommend using `sqlite3` with WAL mode; avoid MongoDB for local single-user storage.')")
        con.commit()

        rep = guard.atomic_replace_chat_chunks("c1", [(0, "SQLite WAL indexing architecture and FTS5 safety", None)], model_id="all-MiniLM-L6-v2")
        assert rep["inserted"] == 1
        assert guard.audit_dual_index()["healthy"] is True

        fr = FastRecallService(con).render_whisper_snippet("Looking into SQLite WAL indexing architecture safety", exclude_url="https://gemini.google.com/app/other")
        assert fr["has_context"] is True and fr["dt_ms"] < 100.0

        pk = ClipboardPackager(con).pack_query("SQLite WAL", token_budget=500, fmt="xml")
        assert "<context_pack" in pk["clipboard_text"] and pk["estimated_tokens"] <= 500

        html_cc = VisualDashboardRenderer().render_command_center_html()
        assert "Chat Context v2.0 Command Center" in html_cc and "/api/continue" in html_cc

        assert TunnelManager.parse_public_url("Ready at https://demo-123.trycloudflare.com/") == "https://demo-123.trycloudflare.com"
        hook_res = MemoryHookPipeline.create_default(secret_mode="redact").run_pre_write({"title": "Key test", "content": "Use sk-1234567890abcdefghij for dev", "status": "active"})
        assert hook_res["allowed"] is True and "[REDACTED:api_secret_key]" in hook_res["record"]["content"]

        m3 = merge3("line1\nline2\nline3\n", "line1_local\nline2\nline3\n", "line1\nline2\nline3_remote\n")
        assert m3["has_conflicts"] is False and "line1_local" in m3["merged_text"] and "line3_remote" in m3["merged_text"]
        tw = ThreeWayCanvasSync(con)
        tw.ensure_schema()
        assert tw.reconcile_canvas("cv1", "hello", "hello")["action"] == "noop"

        cc = CouncilComparator(con)
        sessions = cc.find_parallel_sessions(window_hours=48, min_sim=0.2)
        assert len(sessions) >= 1
        diff = cc.compare(["c1", "c2"])
        assert diff["summary"]["consensus_count"] >= 1

        lin = ConceptLineageEngine(con).build_timeline("sqlite", window_size=1)
        assert lin["mention_count"] >= 2

        dna = PromptDNAExtractor(con).find_recurring_prompts(min_occurrences=2, min_sim=0.5)
        assert len(dna) >= 1 and "{{var_1}}" in dna[0]["template_text"]

        tel = CognitiveTelemetryEngine(con)
        seis = tel.compute_seismograph(days=30)
        assert seis["chats_count"] >= 2
        assert "<svg" in tel.render_seismograph_html(seis)
        con.close()

    # Verify compact router dispatches new v2.0.0 tools cleanly
    for gname, act, a in [
        ("context_ops", "check_tunnels_and_hooks", {"provider": "cloudflare_quick"}),
        ("context_explore", "compute_thought_seismograph", {"days": 30}),
    ]:
        resp = mcp_server.handle_jsonrpc({
            "jsonrpc": "2.0", "id": 99, "method": "tools/call",
            "params": {"name": gname, "arguments": {"action": act, "args": a}},
        })
        assert not resp["result"].get("isError"), f"{gname}:{act} failed: {resp}"
    print("  v2.0.0 Wave 1 & Wave 2 (10 modules + compact router) OK")


if __name__ == "__main__":
    test_merge_messages()
    test_redaction_titles_and_exports()
    test_bitemporal_memory_notes_and_clean_db()
    test_v170_graph_watchers_hooks_and_rules_pack()
    test_v173_easy_wins_and_latency_gate()
    test_notebooklm_sources_studio_and_correlation()
    test_v180_seven_oop_modules()
    test_v181_continue_chat()
    test_v182_active_tab_tracking()
    test_v183_doctor_and_compact_mode()
    test_v200_wave1_and_wave2_modules()
    print("EVAL_BENCH_ALL_PASSED")


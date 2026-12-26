"""Unit tests for v2.10.0 ARM harvest (organize_items, general/plugin taxonomy, upload_zip) and message-level verbatim prompt export."""
from __future__ import annotations

import base64
import io
import json
import os
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from ctx import db, mcp_server, plugins, server


def _make_zip_b64(files: dict[str, str]) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content.encode("utf-8"))
    return base64.b64encode(buf.getvalue()).decode("ascii")


class TestV2100ArmAndPromptExport(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._orig_root = db.ROOT
        self._orig_db_path = db.DB_PATH
        db.ROOT = self.root
        db.DB_PATH = self.root / "data" / "context.db"
        db.init_db()

        con = db.connect()
        try:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) "
                "VALUES ('c1', 'gemini', 'Chat Context Planning', '2026-10-01T10:00:00Z', '2026-10-01T11:00:00Z', 4, 'default')"
            )
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) "
                "VALUES ('c2', 'claude', 'MCP Architecture', '2026-11-15T09:00:00Z', '2026-11-15T10:00:00Z', 3, 'default')"
            )
            msgs = [
                ("c1", 0, "user", "2026-10-01T10:01:00Z", "Can we add zip upload through the MCP server?"),
                ("c1", 1, "assistant", "2026-10-01T10:02:00Z", "Yes, we can add a safe upload_zip tool."),
                ("c1", 2, "user", "2026-10-01T10:05:00Z", "Also what is the weather like in Sydney?"),
                ("c1", 3, "user", "2026-10-01T10:09:00Z", "Seriously though we need zip upload support soon."),
                ("c2", 0, "user", "2026-11-15T09:01:00Z", "Let's check the search latency benchmarks."),
                ("c2", 1, "user", "2026-11-15T09:10:00Z", "Please build the zip upload feature into MCP."),
                ("c2", 2, "assistant", "2026-11-15T09:11:00Z", "On it."),
            ]
            con.executemany(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                msgs,
            )
            con.executemany(
                "INSERT INTO chunks (chat_id, idx, text) VALUES (?, ?, ?)",
                [(c, i, t) for c, i, _r, _ts, t in msgs],
            )
            con.execute(
                "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) "
                "VALUES ('cv1', 'c1', 'Fractal Search Spec', '# Fractal Search Specification\\nUses Gen 6 int8 and PDX 74-byte vector quantization with high recall.', 'markdown', 'default', '2026-10-01T10:30:00Z')"
            )
            con.execute(
                "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) "
                "VALUES ('cv2', 'c2', 'Ethics Notes', '# Ethics Notes\\nDetailed notes on benefit dynamics, moral values, and decision frameworks.', 'markdown', 'default', '2026-11-15T09:30:00Z')"
            )
            con.commit()
        finally:
            con.close()

    def tearDown(self):
        db.ROOT = self._orig_root
        db.DB_PATH = self._orig_db_path
        self._tmp.cleanup()

    def test_vft_taxonomy_and_delta_queue_and_annotations(self):
        # Without local plugins enabled, non-general preset falls back cleanly to general
        orig_env = os.environ.get("CHAT_CONTEXT_ENABLE_LOCAL_PLUGINS")
        orig_p_root = plugins.ROOT
        orig_p_data = plugins.DATA_ROOT
        try:
            os.environ["CHAT_CONTEXT_ENABLE_LOCAL_PLUGINS"] = "0"
            plugins.reset_plugin_cache()
            fallback = mcp_server._call_tool("canvases", {"mode": "get_taxonomy", "preset": "custom_domain"})
            self.assertEqual(fallback["preset"], "general")
            self.assertIn("requires an enabled local plugin", fallback.get("note", ""))

            # With an enabled local plugin providing a custom taxonomy preset, it loads cleanly
            pdir = self.root / "plugins" / "sample_domain"
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "plugin.py").write_text("", encoding="utf-8")
            (pdir / "taxonomy.py").write_text(
                "def get_preset_taxonomy(preset):\n"
                "    if preset == 'sample_domain':\n"
                "        return ({'Logic': ['Algorithms', 'Systems'], 'Psychology': ['Psychoanalysis']}, {'Logic': 'Deductive systems.', 'Psychology': 'Study of mind.'})\n"
                "    return None\n",
                encoding="utf-8",
            )
            plugins.ROOT = self.root
            plugins.DATA_ROOT = self.root
            os.environ["CHAT_CONTEXT_ENABLE_LOCAL_PLUGINS"] = "1"
            plugins.reset_plugin_cache()
            tax = mcp_server._call_tool("canvases", {"mode": "get_taxonomy", "preset": "sample_domain"})
            self.assertEqual(tax["preset"], "sample_domain")
            self.assertEqual(len(tax["categories"]), 2)
            self.assertIn("Psychoanalysis", tax["categories"]["Psychology"])

            q1 = mcp_server._call_tool("canvases", {"mode": "queue_unsummarized", "kind": "canvases"})
            self.assertEqual(q1["total_pending"], 2)

            res = mcp_server._call_tool("canvases", {
                "mode": "save_annotation",
                "items": [
                    {
                        "target_type": "canvas",
                        "target_id": "cv1",
                        "summary": "Spec for Gen 6 fractal int8 and PDX vector search.",
                        "tags": {"Logic": ["Algorithms", "VectorSearch"]},
                        "project_name": "Chat Context",
                    },
                    {
                        "target_type": "chat",
                        "target_id": "c1",
                        "summary": "Planned MCP zip upload and fractal search.",
                        "topics": [{"name": "MCP Uploads", "summary": "Discussed zip upload", "aspects": [{"name": "Safety", "summary": "Block zip-slip"}]}],
                        "tags": {"Logic": ["Systems"]},
                        "project_name": "Chat Context",
                    },
                ],
            })
            self.assertEqual(res["updated"], 2)
            self.assertEqual(res["errors"], [])

            # Delta queue should now have only 1 unsummarized canvas (cv2)
            q2 = mcp_server._call_tool("canvases", {"mode": "queue_unsummarized", "kind": "canvases"})
            self.assertEqual(q2["total_pending"], 1)
            self.assertEqual(q2["items"][0]["id"], "cv2")

            # Custom subtag 'VectorSearch' should have been persisted into taxonomy
            tax2 = mcp_server._call_tool("canvases", {"mode": "get_taxonomy", "preset": "sample_domain"})
            self.assertIn("VectorSearch", tax2["categories"]["Logic"])

            # Project & tag filtering
            listed = mcp_server._call_tool("canvases", {
                "mode": "list_by_project",
                "kind": "canvases",
                "project_name": "Chat Context",
                "tag": "VectorSearch",
            })
            self.assertEqual(listed["returned"], 1)
            self.assertEqual(listed["items"][0]["id"], "cv1")
        finally:
            plugins.ROOT = orig_p_root
            plugins.DATA_ROOT = orig_p_data
            if orig_env is None:
                os.environ.pop("CHAT_CONTEXT_ENABLE_LOCAL_PLUGINS", None)
            else:
                os.environ["CHAT_CONTEXT_ENABLE_LOCAL_PLUGINS"] = orig_env
            plugins.reset_plugin_cache()

    def test_upload_zip_safe_and_blocks_zip_slip(self):
        good_b64 = _make_zip_b64({
            "README.md": "# Bundle\nHello from MCP upload!",
            "src/helper.py": "def add(a, b): return a + b\n",
        })
        up = mcp_server._call_tool("canvases", {
            "mode": "upload_zip",
            "filename": "my_bundle.zip",
            "zip_b64": good_b64,
            "project_name": "Chat Context",
            "summary": "Test helper bundle.",
            "tags": {"Logic": ["Programming"]},
        })
        self.assertEqual(up["status"], "uploaded")
        self.assertEqual(up["file_count"], 2)
        self.assertTrue(Path(up["zip_path"]).exists())

        fetched = mcp_server._call_tool("canvases", {"mode": "get", "canvas_id": up["canvas_id"]})
        self.assertIn("Hello from MCP upload!", fetched["content"])

        # Zip-slip must be rejected
        evil_b64 = _make_zip_b64({"../../etc/evil.txt": "nope"})
        bad = mcp_server._call_tool("canvases", {
            "mode": "upload_zip",
            "filename": "evil.zip",
            "zip_b64": evil_b64,
        })
        self.assertIn("error", bad)
        self.assertIn("zip-slip", bad["error"].lower())

    def test_message_level_verbatim_prompt_export_and_ask_counts(self):
        out_json = str(self.root / "data" / "exports" / "zip_asks.json")
        res = mcp_server._call_tool("get_chat", {
            "mode": "export_prompts",
            "query": "zip upload",
            "match_messages_only": True,
            "match_mode": "keyword",
            "clean": False,
            "dedupe_repeated": False,
            "out_path": out_json,
        })
        self.assertEqual(res["mode"], "file_export")
        self.assertTrue(res["match_messages_only"])
        counts = res["ask_counts"]
        self.assertEqual(counts["total_matching_prompts"], 3)
        self.assertEqual(counts["unique_chats"], 2)
        self.assertEqual(counts["first_asked"], "2026-10-01T10:01:00Z")
        self.assertEqual(counts["last_asked"], "2026-11-15T09:10:00Z")

        data = json.loads(Path(res["out_path"]).read_text(encoding="utf-8"))
        all_texts = [m["text"] for ch in data["chats"] for m in ch["messages"]]
        self.assertEqual(len(all_texts), 3)
        self.assertTrue(all("zip" in t.lower() and "upload" in t.lower() for t in all_texts))
        # Unrelated user prompt from c1 must NOT leak into the export
        self.assertFalse(any("Sydney" in t for t in all_texts))


    def test_general_tags_default_embedded_instructions_and_api_visibility(self):
        # Default taxonomy should be general (not explicit VFT)
        tax_default = mcp_server._call_tool("canvases", {"mode": "get_taxonomy"})
        self.assertEqual(tax_default["preset"], "general")
        self.assertIn("Engineering", tax_default["categories"])

        # queue_unsummarized must embed direct AI workflow instructions
        q = mcp_server._call_tool("canvases", {"mode": "queue_unsummarized", "kind": "canvases"})
        self.assertIn("instructions", q)
        self.assertIn("save_annotation", q["instructions"])

        # Save flat general tags & summary on cv1
        mcp_server._call_tool("canvases", {
            "mode": "save_annotation",
            "target_type": "canvas",
            "target_id": "cv1",
            "summary": "Gen 6 fractal search spec with int8 and PDX.",
            "tags": ["search", "mcp", "performance"],
            "project_name": "Chat Context",
        })

        from ctx import server
        con = db.connect()
        try:
            cv_items = server._query_canvases(con, sort="recent", k=10)
            cv1 = next(x for x in cv_items if x["id"] == "cv1")
            cv2 = next(x for x in cv_items if x["id"] == "cv2")
            self.assertTrue(cv1["has_summary"])
            self.assertIn("Gen 6 fractal", cv1["summary"])
            self.assertEqual(cv1["tags"], ["search", "mcp", "performance"])
            self.assertEqual(cv1["project_name"], "Chat Context")
            self.assertFalse(cv2["has_summary"])

            stamp = server.organize_stamp(con=con)
            self.assertTrue(bool(stamp["latest_summarized_at"]))
        finally:
            con.close()

        # Verify version stays in sync across VERSION, app, and extension manifest
        expected_v = Path("VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(server.app.version, expected_v)
        manifest_v = json.loads(Path("extension/chrome_extension/manifest.json").read_text(encoding="utf-8"))["version"]
        self.assertEqual(manifest_v, expected_v)

    def test_trello_semantic_gluon_projects_subprojects_and_dependencies(self):
        # 1. Add project-wide anti-desire (is_not) on root project "Chat Context"
        guard = mcp_server._call_tool("memory_notes", {
            "mode": "save",
            "title": "No offline LLM billing daemon",
            "content": "Never run paid background offline LLM summarization daemons.",
            "category": "task",
            "project_name": "Chat Context",
            "gluon_vertex": "is_not",
        })
        self.assertTrue(guard["ok"])

        # 2. Add a conflicting task in a SUB-PROJECT using shorthand "Chat Context/MCP Server"
        #    Parent project is_not guardrail must inherit down and auto-block it (Green Primary)!
        bad_task = mcp_server._call_tool("memory_notes", {
            "mode": "save",
            "title": "Run background offline LLM daemon",
            "content": "Schedule an offline LLM summarization daemon for nightly tags.",
            "category": "task",
            "project_name": "Chat Context/MCP Server",
            "gluon_vertex": "can_be",
        })
        self.assertEqual(bad_task["project_name"], "Chat Context")
        self.assertEqual(bad_task["sub_project"], "MCP Server")
        self.assertEqual(bad_task["task_status"], "blocked")
        self.assertTrue(len(bad_task["gluon_conflicts"]) >= 1)
        self.assertTrue(bad_task["gluon_conflicts"][0]["inherited_from_parent"])

        # 3. Add two dependency-linked tasks in sub-project "Search Engine"
        t1 = mcp_server._call_tool("memory_notes", {
            "mode": "save",
            "title": "Benchmark Gen 6 PDX",
            "content": "Run 1M single-core recall benchmark.",
            "category": "task",
            "project_name": "Chat Context",
            "sub_project": "Search Engine",
            "gluon_vertex": "can_be",
            "priority": "p1",
        })
        t2 = mcp_server._call_tool("memory_notes", {
            "mode": "save",
            "title": "Ship Gen 6 PDX default",
            "content": "Switch auto backend to FractalPDX after benchmark passes.",
            "category": "task",
            "project_name": "Chat Context",
            "sub_project": "Search Engine",
            "gluon_vertex": "will_be",
            "depends_on": [t1["id"]],
        })

        # Before t1 is done, only t1 is ready; t2 is blocked
        ready1 = mcp_server._call_tool("memory_notes", {"mode": "ready", "project_name": "Chat Context", "sub_project": "Search Engine", "compact": False})
        ready_ids_1 = [x["id"] for x in ready1["ready_tasks"]]
        self.assertIn(t1["id"], ready_ids_1)
        self.assertNotIn(t2["id"], ready_ids_1)
        # Parent guardrail should be visible on sub-project board
        self.assertTrue(any(g["id"] == guard["id"] for g in ready1["guardrails"]))

        # Mark t1 done -> t2 becomes ready!
        mcp_server._call_tool("memory_notes", {"mode": "update", "note_id": t1["id"], "task_status": "done"})
        ready2 = mcp_server._call_tool("memory_notes", {"mode": "ready", "project_name": "Chat Context", "sub_project": "Search Engine", "compact": False})
        ready_ids_2 = [x["id"] for x in ready2["ready_tasks"]]
        self.assertIn(t2["id"], ready_ids_2)

        # Supersede t2 -> old note moves to was_like + cancelled
        sup = mcp_server._call_tool("memory_notes", {
            "mode": "supersede",
            "old_note_id": t2["id"],
            "title": "Ship Gen 6 Int8 + PDX dual mode",
            "content": "Expose both FractalInt8 and FractalPDX in config.",
            "gluon_vertex": "will_be",
        })
        self.assertTrue(sup["ok"])
        con = db.connect()
        try:
            old_r = con.execute("SELECT gluon_vertex, task_status, status FROM memory_notes WHERE id=?", (t2["id"],)).fetchone()
            self.assertEqual(old_r["gluon_vertex"], "was_like")
            self.assertEqual(old_r["task_status"], "cancelled")
            self.assertEqual(old_r["status"], "superseded")
        finally:
            con.close()

        # Verify project/sub-project rollup tree & bundled skill file
        board = mcp_server._call_tool("memory_notes", {"mode": "board", "project_name": "Chat Context", "compact": False})
        self.assertIn("Chat Context", board["projects"])
        self.assertIn("MCP Server", board["projects"]["Chat Context"]["sub_projects"])
        self.assertIn("Search Engine", board["projects"]["Chat Context"]["sub_projects"])
        self.assertIn("# Project Board", board["markdown"])
        self.assertTrue(Path("skills/chat-context-project-manager/SKILL.md").exists())

    def test_dashboard_project_board_and_prompt_export_endpoints(self):
        from fastapi.testclient import TestClient
        from ctx import server

        client = TestClient(server.app)
        # Dashboard serves the new Projects button & Kanban modal
        html = client.get("/").text
        self.assertIn("btn-projects-board", html)
        self.assertIn("pm-board-modal", html)
        self.assertIn("btn-export-my-prompts", html)

        # Create, move, read board, supersede via REST API
        c = client.post("/api/tasks/create", json={
            "title": "Build Kanban UI",
            "content": "Add drag-and-drop project board to Dashboard",
            "project_name": "Chat Context/Dashboard",
            "gluon_vertex": "can_be",
            "priority": "p1",
        }).json()
        self.assertTrue(c["ok"])
        tid = c["id"]

        m = client.post("/api/tasks/move", json={"note_id": tid, "task_status": "in_progress"}).json()
        self.assertTrue(m["ok"])

        b = client.get("/api/tasks/board?project=Chat+Context&sub_project=Dashboard").json()
        self.assertEqual(len(b["columns"]["in_progress"]), 1)
        self.assertEqual(b["columns"]["in_progress"][0]["id"], tid)

        # Export verbatim prompts via REST API
        pe = client.post("/api/export/prompts", json={
            "query": "zip upload",
            "match_mode": "keyword",
            "match_messages_only": True,
        }).json()
        self.assertEqual(pe["ask_counts"]["total_matching_prompts"], 3)

    def test_gdrive_stub_hydration_replaces_with_real_files_and_protects_against_downgrade(self):
        from ctx.arm_organize import hydrate_gdrive_stubs
        from ctx import ingest
        con = db.connect()
        try:
            # 1. Insert 3 Drive stubs: Doc, Sheet, and Private Doc (login HTML)
            con.execute(
                "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) VALUES "
                "('gdrive-doc1234567890', 'c1', 'Architecture Spec', "
                "'Google Workspace Artifact (document)\nDrive ID: doc1234567890\nURL: https://docs.google.com/document/d/doc1234567890', "
                "'gdrive_link', 'default', '2026-12-14T00:00:00Z'),"
                "('gdrive-sht1234567890', 'c1', 'Budget Sheet', "
                "'Google Workspace Artifact (spreadsheets)\nDrive ID: sht1234567890\nURL: https://docs.google.com/spreadsheets/d/sht1234567890', "
                "'gdrive_link', 'default', '2026-12-14T00:00:00Z'),"
                "('gdrive-prv1234567890', 'c1', 'Private Doc', "
                "'Google Workspace Artifact (document)\nDrive ID: prv1234567890\nURL: https://docs.google.com/document/d/prv1234567890', "
                "'gdrive_link', 'default', '2026-12-14T00:00:00Z')"
            )
            con.commit()

            def fake_fetcher(url, headers=None):
                if "doc1234567890" in url:
                    return 200, "text/markdown", "# Architecture Spec\n\nFull hydrated document body with real content."
                if "sht1234567890" in url:
                    return 200, "text/csv", "Item,Cost\nServer,20\nDomain,12\n"
                if "prv1234567890" in url:
                    return 200, "text/html", "<html><head><title>Sign in - Google Accounts</title></head><body>ServiceLogin</body></html>"
                return 404, "", ""

            res = hydrate_gdrive_stubs(con, db.ROOT, limit=10, access_token="", fetcher=fake_fetcher)
            self.assertTrue(res["ok"])
            self.assertEqual(res["total_stubs"], 3)
            self.assertEqual(res["hydrated"], 2)
            self.assertEqual(res["requires_auth"], 1)

            # Verify Doc was replaced in-place with real Markdown + written to disk
            doc_row = con.execute("SELECT type, content, file_path FROM canvases WHERE id='gdrive-doc1234567890'").fetchone()
            self.assertEqual(doc_row["type"], "markdown")
            self.assertIn("Full hydrated document body", doc_row["content"])
            self.assertTrue(Path(doc_row["file_path"]).exists())

            # Verify Sheet was replaced in-place with CSV
            sht_row = con.execute("SELECT type, content FROM canvases WHERE id='gdrive-sht1234567890'").fetchone()
            self.assertEqual(sht_row["type"], "csv")
            self.assertIn("Item,Cost", sht_row["content"])

            # Verify Private Doc was NOT overwritten with Google Sign-In HTML
            prv_row = con.execute("SELECT type, content FROM canvases WHERE id='gdrive-prv1234567890'").fetchone()
            self.assertEqual(prv_row["type"], "gdrive_link")
            self.assertIn("Drive ID: prv1234567890", prv_row["content"])

            # Verify re-ingesting the same chat with the 3-line stub NEVER downgrades the hydrated Doc
            ingest.ingest_payload(con, {
                "url": "https://gemini.google.com/app/test-hydrate-guard",
                "title": "Test Hydrate Guard",
                "source": "gemini",
                "messages": [{"role": "user", "text": "hello"}, {"role": "assistant", "text": "world"}],
                "canvases": [{
                    "id": "gdrive-doc1234567890",
                    "title": "Architecture Spec",
                    "type": "gdrive_link",
                    "content": "Google Workspace Artifact (document)\nDrive ID: doc1234567890\nURL: https://docs.google.com/document/d/doc1234567890",
                }],
            })
            doc_after = con.execute("SELECT type, content FROM canvases WHERE id='gdrive-doc1234567890'").fetchone()
            self.assertEqual(doc_after["type"], "markdown")
            self.assertIn("Full hydrated document body", doc_after["content"])
        finally:
            con.close()

    def test_gdrive_stub_hydration_multi_account_cascade(self):
        from ctx.arm_organize import hydrate_gdrive_stubs
        con = db.connect()
        try:
            con.execute(
                "INSERT INTO canvases (id, chat_id, title, content, type, workspace, updated) VALUES "
                "('gdrive-acct2doc1234', 'c1', 'Account 2 Notes', "
                "'Google Workspace Artifact (document)\nDrive ID: acct2doc1234\nURL: https://docs.google.com/document/d/acct2doc1234', "
                "'gdrive_link', 'default', '2026-12-14T00:00:00Z'),"
                "('gdrive-acct3doc1234', 'c1', 'Account 3 Sheet', "
                "'Google Workspace Artifact (spreadsheets)\nDrive ID: acct3doc1234\nURL: https://docs.google.com/spreadsheets/d/acct3doc1234', "
                "'gdrive_link', 'default', '2026-12-14T00:00:00Z')"
            )
            con.commit()

            def multi_fetcher(url, headers=None):
                auth = (headers or {}).get("Authorization", "")
                if "acct2doc1234" in url:
                    if auth == "Bearer tok_drive2":
                        return 200, "text/markdown", "# Account 2 Notes\n\nHydrated via drive2!"
                    return 404, "", ""
                if "acct3doc1234" in url:
                    if auth == "Bearer tok_drive3":
                        return 200, "text/csv", "ColA,ColB\n1,2\n"
                    return 403, "", ""
                return 404, "", ""

            res = hydrate_gdrive_stubs(
                con,
                db.ROOT,
                limit=10,
                access_tokens=[("VFT", "tok_vft"), ("drive2", "tok_drive2"), ("drive3", "tok_drive3")],
                fetcher=multi_fetcher,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["hydrated"], 2)
            self.assertEqual(res["remotes_checked"], ["VFT", "drive2", "drive3"])
            by_id = {it["id"]: it for it in res["items"]}
            self.assertEqual(by_id["gdrive-acct2doc1234"]["hydrated_by_remote"], "drive2")
            self.assertEqual(by_id["gdrive-acct3doc1234"]["hydrated_by_remote"], "drive3")
        finally:
            con.close()

if __name__ == "__main__":
    unittest.main()

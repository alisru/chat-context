"""v2.6.0 MCP Server Full & Compact audit test suite."""
import json
import random
import tempfile
import unittest
from pathlib import Path

from ctx import db, mcp_server
from ctx.storage_codec import TEXT_ZLIB_MAGIC, compress_text


def _rpc(method, params=None, req_id=1, compact=False):
    req = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        req["id"] = req_id
    if params is not None:
        req["params"] = params
    return mcp_server.handle_jsonrpc(req, compact=compact)


def _call_rpc(name, arguments=None, req_id=1, compact=False):
    params = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    resp = _rpc("tools/call", params=params, req_id=req_id, compact=compact)
    result = resp["result"]
    payload = json.loads(result["content"][0]["text"])
    return result, payload


class TestMCPFullAndCompactCatalog(unittest.TestCase):
    def test_full_and_compact_tool_counts_and_bijection(self):
        full_names = [t["name"] for t in mcp_server.TOOLS]
        self.assertEqual(len(full_names), 69)
        self.assertEqual(len(set(full_names)), 69)

        compact_tools = mcp_server.get_compact_tools()
        compact_names = [t["name"] for t in compact_tools]
        self.assertEqual(len(compact_names), 18)
        self.assertEqual(len(set(compact_names)), 18)

        routers = set(mcp_server._COMPACT_GROUPS.keys())
        self.assertEqual(routers, {"context_explore", "memory_manage", "context_ops"})

        core = set(mcp_server._COMPACT_CORE_NAMES)
        router_actions = []
        for gname, spec in mcp_server._COMPACT_GROUPS.items():
            self.assertIn(gname, compact_names)
            router_actions.extend(spec["actions"])

        # No duplicate router actions, no overlap with core, exact coverage of all 54 full tools
        self.assertEqual(len(router_actions), len(set(router_actions)))
        self.assertEqual(core & set(router_actions), set())
        self.assertEqual(core | set(router_actions), set(full_names))

        # Every tool schema must be a valid object schema
        for tool in mcp_server.TOOLS + compact_tools:
            schema = tool.get("inputSchema")
            self.assertIsInstance(schema, dict, f"Missing inputSchema on {tool['name']}")
            self.assertEqual(schema.get("type"), "object")


class TestMCPProtocolHandling(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="ctx_mcp_proto_")
        self._orig_db = db.DB_PATH
        self._orig_root = db.ROOT
        db.ROOT = Path(self._td.name)
        db.DB_PATH = Path(self._td.name) / "data" / "empty.sqlite"
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self._orig_db
        db.ROOT = self._orig_root
        self._td.cleanup()

    def test_initialize_notifications_ping_and_tools_list(self):
        init_full = _rpc("initialize", {"protocolVersion": "2025-11-25"}, req_id=1, compact=False)
        self.assertEqual(init_full["result"]["serverInfo"]["name"], "chat-context")
        self.assertEqual(init_full["result"]["protocolVersion"], "2025-11-25")

        init_compact = _rpc("initialize", {}, req_id=2, compact=True)
        self.assertEqual(init_compact["result"]["serverInfo"]["name"], "chat-context-compact")

        self.assertIsNone(_rpc("notifications/initialized", req_id=None))
        self.assertIsNone(_rpc("notifications/cancelled", {"requestId": 1}, req_id=None))
        self.assertEqual(_rpc("ping", req_id=3)["result"], {})

        full_list = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}}, compact=False, full=True)["result"]["tools"]
        comp_list = _rpc("tools/list", req_id=5, compact=True)["result"]["tools"]
        self.assertEqual(len(full_list), 69)
        self.assertEqual(len(comp_list), 18)

    def test_protocol_errors_invalid_requests_and_unknown_tools(self):
        # Non-dict request -> -32600
        r_bad = mcp_server.handle_jsonrpc("not-a-dict")
        self.assertEqual(r_bad["error"]["code"], -32600)

        # Missing / non-string method -> -32600
        r_nomethod = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 10})
        self.assertEqual(r_nomethod["error"]["code"], -32600)
        r_intmethod = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 11, "method": 42})
        self.assertEqual(r_intmethod["error"]["code"], -32600)

        # Non-dict params -> -32602
        r_badparams = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": ["bad"]})
        self.assertEqual(r_badparams["error"]["code"], -32602)

        # Unknown method with id -> -32601; without id (notification) -> None
        r_unknown_m = _rpc("nonexistent/method", req_id=13)
        self.assertEqual(r_unknown_m["error"]["code"], -32601)
        self.assertIsNone(_rpc("nonexistent/notification", req_id=None))

        # tools/call missing name / non-dict arguments / unknown tool -> isError True
        res_noname, p_noname = _call_rpc("", {})
        self.assertTrue(res_noname.get("isError"))
        self.assertIn("error", p_noname)

        r_badargs = _rpc("tools/call", {"name": "list_recent", "arguments": "not-an-object"}, req_id=14)
        self.assertTrue(r_badargs["result"].get("isError"))

        res_unk, p_unk = _call_rpc("totally_unknown_tool", {})
        self.assertTrue(res_unk.get("isError"))
        self.assertIn("Unknown tool", p_unk["error"])

    def test_missing_required_params_return_clean_errors_without_exceptions(self):
        # Every tool declaring required params must return an error cleanly when called with {}
        for tool in mcp_server.TOOLS:
            name = tool["name"]
            req = tool.get("inputSchema", {}).get("required", [])
            if not req:
                continue
            res, payload = _call_rpc(name, {})
            self.assertTrue(
                res.get("isError"),
                f"Expected isError=True when required params {req} are missing for {name}; got {payload}",
            )
            self.assertIsInstance(payload, dict)
            self.assertTrue(payload.get("error"), f"Expected non-empty error for {name}")

    def test_empty_db_readonly_tools_succeed_cleanly(self):
        readonly_no_req = [
            "list_recent",
            "get_recent_turns",
            "list_canvases",
            "list_topics",
            "orphaned_canvases",
            "unfinished_ideas",
            "list_memory_notes",
            "get_morning_radar",
            "find_stalled_ideas",
            "run_doctor",
            "find_serendipity_bridges",
            "manage_workspaces",
            "audit_index_provenance",
            "check_tunnels_and_hooks",
            "compare_ai_council",
            "extract_prompt_dna",
            "compute_thought_seismograph",
            "get_topic_tree",
            "get_storage_stats",
        ]
        for tname in readonly_no_req:
            res, _ = _call_rpc(tname, {})
            self.assertFalse(res.get("isError"), f"Empty DB call failed for {tname}: {res}")


class TestMCPCompactRouterAndCompressedDB(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="ctx_mcp_pop_")
        self._orig_db = db.DB_PATH
        self._orig_root = db.ROOT
        db.ROOT = Path(self._td.name)
        db.DB_PATH = Path(self._td.name) / "data" / "populated.sqlite"
        db.init_db()

        rng = random.Random(2026)
        words = [
            "stabilizer", "quantum", "syndrome", "qubit", "surface",
            "lattice", "decoder", "threshold", "fidelity", "entanglement",
        ]
        self.long_msg = (
            "Quantum error correction analysis: "
            + " ".join(f"{rng.choice(words)}_{i}_{rng.randint(1000, 9999)}" for i in range(160))
        )
        self.long_canvas = (
            "# Stabilizer Lattice Specification\n"
            + " ".join(f"{rng.choice(words)}_cv_{i}_{rng.randint(1000, 9999)}" for i in range(180))
        )
        comp_msg = compress_text(self.long_msg, min_bytes=32)
        comp_cv = compress_text(self.long_canvas, min_bytes=32)
        self.assertIsInstance(comp_msg, bytes)
        self.assertTrue(comp_msg.startswith(TEXT_ZLIB_MAGIC))
        self.assertIsInstance(comp_cv, bytes)
        self.assertGreater(len(comp_cv), 250)

        con = db.connect()
        try:
            with con:
                con.execute(
                    "INSERT INTO chats (id, source, title, started, updated, n_msgs, url, workspace) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "gemini-zcomp01",
                        "gemini",
                        "Quantum Stabilizer Architecture",
                        "2026-12-01T10:00:00Z",
                        "2026-12-01T12:00:00Z",
                        2,
                        "https://gemini.google.com/app/zcomp01",
                        "default",
                    ),
                )
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                    ("gemini-zcomp01", 0, "user", "2026-12-01T10:00:00Z", comp_msg),
                )
                con.execute(
                    "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?, ?, ?, ?, ?)",
                    ("gemini-zcomp01", 1, "assistant", "2026-12-01T10:05:00Z", comp_msg),
                )
                con.execute(
                    "INSERT INTO canvases (id, chat_id, title, type, content, updated, workspace) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        "cv-zcomp01",
                        "gemini-zcomp01",
                        "Stabilizer Lattice Spec",
                        "markdown",
                        comp_cv,
                        "2026-12-01T10:10:00Z",
                        "default",
                    ),
                )
        finally:
            con.close()

    def tearDown(self):
        db.DB_PATH = self._orig_db
        db.ROOT = self._orig_root
        self._td.cleanup()

    def test_compressed_messages_and_canvases_decode_cleanly(self):
        for tool, args in [
            ("list_recent", {"limit": 5}),
            ("get_recent_turns", {"chat_id": "gemini-zcomp01"}),
            ("get_chat", {"chat_id": "gemini-zcomp01"}),
            ("get_chat_by_url", {"url": "https://gemini.google.com/app/zcomp01"}),
            ("get_context_pack", {"chat_ids": ["gemini-zcomp01"]}),
            ("continue_chat", {"chat_name": "Quantum Stabilizer Architecture"}),
            ("get_digest", {"chat_id": "gemini-zcomp01"}),
        ]:
            res, payload = _call_rpc(tool, args)
            self.assertFalse(res.get("isError"), f"{tool} errored: {payload}")
            serialized = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn("Z6\\u0000\\u0001", serialized, f"Raw zlib header leaked in {tool}")
            self.assertIn("Quantum error correction analysis", serialized, f"Decoded text missing in {tool}")

        # Large (>220B compressed) canvas must NOT truncate mid-zlib-stream in list_canvases
        res_lc, canvases = _call_rpc("list_canvases", {"chat_id": "gemini-zcomp01"})
        self.assertFalse(res_lc.get("isError"))
        self.assertEqual(len(canvases), 1)
        cv = canvases[0]
        self.assertIsInstance(cv["preview"], str)
        self.assertTrue(cv["preview"].startswith("# Stabilizer Lattice Specification"))
        self.assertLessEqual(len(cv["preview"]), 220)
        self.assertEqual(cv["chars"], len(self.long_canvas))

        res_gc, full_cv = _call_rpc("get_canvas", {"canvas_id": "cv-zcomp01"})
        self.assertFalse(res_gc.get("isError"))
        self.assertEqual(full_cv["content"], self.long_canvas)

    def test_compact_router_dispatch_nested_flat_and_errors(self):
        # Nested args via context_explore
        res1, p1 = _call_rpc(
            "context_explore",
            {"action": "get_chat_by_url", "args": {"url": "https://gemini.google.com/app/zcomp01"}},
            compact=True,
        )
        self.assertFalse(res1.get("isError"))
        self.assertEqual(p1["chat"]["id"], "gemini-zcomp01")

        # Flat kwargs via context_explore
        res2, p2 = _call_rpc(
            "context_explore",
            {"action": "list_canvases", "chat_id": "gemini-zcomp01"},
            compact=True,
        )
        self.assertFalse(res2.get("isError"))
        self.assertEqual(len(p2), 1)

        # memory_manage lifecycle via compact router
        _, saved = _call_rpc(
            "save_memory_note",
            {"title": "Decoder Threshold", "content": "Use MWPM decoder with 1% threshold", "entity_key": "qec.decoder"},
            compact=True,
        )
        self.assertTrue(saved.get("ok"))
        note_id = saved["id"]

        res_upd, upd = _call_rpc(
            "memory_manage",
            {"action": "update_memory_note", "args": {"note_id": note_id, "tags": "qec,mwpm"}},
            compact=True,
        )
        self.assertFalse(res_upd.get("isError"))
        self.assertTrue(upd.get("ok"))

        # FTS5 punctuation & reserved-word safety in list_memory_notes
        res_notes, notes = _call_rpc("list_memory_notes", {"query": 'MWPM AND "decoder" NOT (threshold!)'}, compact=True)
        self.assertFalse(res_notes.get("isError"))
        self.assertGreaterEqual(len(notes), 1)

        # context_ops dispatch
        res_ops, ops = _call_rpc("context_ops", {"action": "get_storage_stats", "args": {}}, compact=True)
        self.assertFalse(res_ops.get("isError"))
        self.assertIsInstance(ops, dict)

        # Router error cases: unknown action, cross-router action, non-dict args
        res_bad_act, p_bad_act = _call_rpc("context_explore", {"action": "nonexistent_action"}, compact=True)
        self.assertTrue(res_bad_act.get("isError"))
        self.assertIn("Unknown action", p_bad_act["error"])

        res_wrong_r, _ = _call_rpc("memory_manage", {"action": "run_doctor"}, compact=True)
        self.assertTrue(res_wrong_r.get("isError"))

        res_bad_sub, p_bad_sub = _call_rpc("context_ops", {"action": "run_doctor", "args": "not-a-dict"}, compact=True)
        self.assertTrue(res_bad_sub.get("isError"))
        self.assertIn("Invalid 'args'", p_bad_sub["error"])

    def test_notebook_overview_missing_url_reports_not_found(self):
        res, payload = _call_rpc(
            "get_notebook_overview",
            {"url": "https://notebooklm.google.com/notebook/missing999"},
        )
        self.assertTrue(res.get("isError"))
        self.assertIn("Notebook not found", payload["error"])


if __name__ == "__main__":
    unittest.main()

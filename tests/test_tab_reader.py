import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ctx import config, db, mcp_server, server, tab_reader


class TestTabReader(unittest.TestCase):
    def setUp(self):
        tab_reader.clear_read_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.orig_db_path = db.DB_PATH
        self.orig_cfg_path = config.CONFIG_PATH
        self.orig_share_env = os.environ.get("CHAT_CONTEXT_SHARE_KEYS_PATH")

        db.DB_PATH = self.root / "test_tab_reader.sqlite"
        config.CONFIG_PATH = self.root / "config.json"
        os.environ["CHAT_CONTEXT_SHARE_KEYS_PATH"] = str(self.root / "share_keys.json")
        db.init_db(db.DB_PATH)
        self.client = TestClient(server.app)

    def tearDown(self):
        tab_reader.clear_read_cache()
        db.DB_PATH = self.orig_db_path
        config.CONFIG_PATH = self.orig_cfg_path
        if self.orig_share_env is None:
            os.environ.pop("CHAT_CONTEXT_SHARE_KEYS_PATH", None)
        else:
            os.environ["CHAT_CONTEXT_SHARE_KEYS_PATH"] = self.orig_share_env
        self._tmp.cleanup()

    def test_finalize_redacts_secrets_filters_query_and_paginates(self):
        raw = {
            "ok": True,
            "tab_id": 42,
            "window_id": 1,
            "title": "Docs Page",
            "url": "https://example.com/guide?token=SECRETVALUE1234567890",
            "selector": "main",
            "content": "\n".join(
                [
                    "# Intro",
                    "First line",
                    "Key value sk-1234567890abcdefghijklmnop appears here",
                    "Unrelated middle line",
                    "Footer note",
                ]
            ),
        }
        res = tab_reader.finalize_read_result(
            raw,
            fmt="markdown",
            selector="main",
            query="key value",
            max_chars=500,
            offset=0,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["redacted"])
        self.assertNotIn("SECRETVALUE1234567890", res["url"])
        self.assertNotIn("sk-1234567890abcdefghijklmnop", res["content"])
        self.assertEqual(res["query_matches"], 1)
        self.assertIn("First line", res["content"])
        self.assertIn("Unrelated middle line", res["content"])
        self.assertNotIn("Footer note", res["content"])

        long_raw = {
            "ok": True,
            "tab_id": 99,
            "url": "https://example.com/long",
            "title": "Long",
            "selector": "body",
            "content": "A" * 700 + "B" * 400,
        }
        p1 = tab_reader.finalize_read_result(long_raw, fmt="text", max_chars=600, offset=0)
        self.assertTrue(p1["truncated"])
        self.assertEqual(p1["returned_chars"], 600)
        self.assertEqual(p1["next_offset"], 600)

        p2 = tab_reader.finalize_read_result(long_raw, fmt="text", max_chars=600, offset=p1["next_offset"])
        self.assertFalse(p2["truncated"])
        self.assertEqual(p2["returned_chars"], 500)
        self.assertNotIn("next_offset", p2)

    def test_diff_mode_baseline_unchanged_and_unified_diff(self):
        base_raw = {
            "ok": True,
            "tab_id": 7,
            "url": "https://example.com/status",
            "title": "Status",
            "selector": "main",
            "content": "Line 1\nCount: 3\nLine 3",
        }
        r1 = tab_reader.finalize_read_result(base_raw, fmt="text", diff=True)
        self.assertTrue(r1["diff"])
        self.assertTrue(r1["diff_baseline"])
        self.assertIn("Count: 3", r1["content"])

        r2 = tab_reader.finalize_read_result(base_raw, fmt="text", diff=True)
        self.assertTrue(r2["diff"])
        self.assertTrue(r2["unchanged"])
        self.assertEqual(r2["content"], "")
        self.assertEqual(r2["returned_chars"], 0)

        updated = dict(base_raw, content="Line 1\nCount: 4\nLine 3")
        r3 = tab_reader.finalize_read_result(updated, fmt="text", diff=True)
        self.assertTrue(r3["diff"])
        self.assertFalse(r3["unchanged"])
        self.assertIn("-Count: 3", r3["content"])
        self.assertIn("+Count: 4", r3["content"])

    def test_server_read_and_read_result_round_trip(self):
        # Clear queue and seed open tab state
        with server._OPEN_TABS_LOCK:
            server._OPEN_TABS_CMD_QUEUE.clear()
            server._OPEN_TABS_EVENT.clear()
            server._OPEN_TABS_STATE["tabs"] = [
                {
                    "tab_id": 555,
                    "window_id": 10,
                    "title": "Demo Tab",
                    "url": "https://example.com/demo",
                    "chat_id": "gemini-demo123",
                }
            ]

        # Invalid format returns 400
        bad = self.client.post("/api/open-tabs/read", json={"format": "screenshot"})
        self.assertEqual(bad.status_code, 400)

        # Oversized read-result returns 413
        big = self.client.post(
            "/api/open-tabs/read-result",
            content=(b" " * (2 * 1024 * 1024 + 16)),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(big.status_code, 413)

        # Simulate extension picking up command from _OPEN_TABS_CMD_QUEUE and posting result
        result_holder: dict = {}

        def _fake_extension():
            pending = self.client.get("/api/open-tabs/pending?wait_s=5").json()
            cmds = pending.get("commands") or []
            cmd = next((c for c in cmds if c.get("action") == "read_tab"), None)
            if not cmd:
                result_holder["error"] = "no_cmd"
                return
            result_holder["cmd"] = cmd
            resp = self.client.post(
                "/api/open-tabs/read-result",
                json={
                    "req_id": cmd["req_id"],
                    "ok": True,
                    "tab_id": 555,
                    "window_id": 10,
                    "title": "Demo Tab",
                    "url": "https://example.com/demo",
                    "selector": "main",
                    "format": cmd["format"],
                    "content": "# Hello World\n\n- item one",
                },
            )
            result_holder["post_status"] = resp.status_code

        worker = threading.Thread(target=_fake_extension, daemon=True)
        worker.start()

        out = self.client.post(
            "/api/open-tabs/read",
            json={"chat_id": "gemini-demo123", "format": "markdown", "timeout_s": 5},
        )
        worker.join(timeout=6)

        self.assertEqual(out.status_code, 200)
        data = out.json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(result_holder.get("post_status"), 200)
        self.assertEqual(result_holder["cmd"]["tab_id"], 555)
        self.assertIn("# Hello World", data["content"])

        # Unknown req_id returns 404
        unk = self.client.post("/api/open-tabs/read-result", json={"req_id": "rt_missing", "ok": True})
        self.assertEqual(unk.status_code, 404)

    def test_mcp_schema_and_scoped_tier_denial(self):
        tools = mcp_server.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )["result"]["tools"]
        local_dev_tool = next(t for t in tools if t["name"] == "local_dev")
        props = local_dev_tool["inputSchema"]["properties"]
        self.assertIn("read_tab", props["mode"]["enum"])
        self.assertEqual(props["format"]["enum"], ["markdown", "text", "a11y", "dom"])

        for tier in ("chats", "canvases", "files", "git"):
            ok_mode, msg_mode = mcp_server._check_tier_permission(tier, "local_dev", {"mode": "read_tab"})
            self.assertFalse(ok_mode, f"{tier} should block local_dev read_tab")
            self.assertIn("not permitted", msg_mode)
            ok_direct, _ = mcp_server._check_tier_permission(tier, "read_tab", {})
            self.assertFalse(ok_direct, f"{tier} should block direct read_tab")

    def test_background_js_syntax_and_chromium_extract_formats(self):
        bg_path = Path(__file__).resolve().parent.parent / "extension" / "chrome_extension" / "background.js"
        self.assertTrue(bg_path.is_file())
        if shutil.which("node"):
            chk = subprocess.run(["node", "--check", str(bg_path)], capture_output=True, text=True, timeout=10)
            self.assertEqual(chk.returncode, 0, chk.stderr)

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed")

        bg_src = bg_path.read_text(encoding="utf-8")
        self.assertIn("shouldRepollNow", bg_src)
        self.assertIn("_reloadingExtension", bg_src)
        self.assertIn("pollPendingTabCommands().catch(() => {});", bg_src)
        self.assertIn("chrome.permissions.contains", bg_src)
        self.assertIn("chrome.permissions.getAll", bg_src)
        m = re.search(r"function _ccExtractTabContent\(opts\)\s*\{.*?\n\}\n\nasync function _handleReadTabCommand", bg_src, re.DOTALL)
        self.assertIsNotNone(m, "Could not locate _ccExtractTabContent in background.js")
        fn_src = m.group(0).split("\n\nasync function _handleReadTabCommand")[0]

        sample_html = """<!doctype html><html><head><title>Sample Guide</title><base href="https://example.com/"></head><body>
        <nav><a href="/home">Home</a></nav>
        <div id="chat-context-drawer">DRAWER_NOISE</div>
        <main>
          <h1>Main Heading</h1>
          <p>Read the <a href="/docs">Docs</a> carefully.</p>
          <p><span>Catalog</span><span>230 shown</span></p>
          <p><span>3D</span><span>★</span><span>Bespoke</span><span>Curving</span></p>
          <p><strong>Hi</strong>, <span>friend</span>. Call f(<code>x</code>) now.</p>
          <div style="display:none">HIDDEN_SECRET</div>
          <script>window.__noise = 1;</script>
          <svg><text>SVG_NOISE</text></svg>
          <ul><li>Alpha</li><li>Beta</li></ul>
          <pre><code class="language-py">print("hi")</code></pre>
          <table><tr><th>Col A</th><th>Col B</th></tr><tr><td>1</td><td>2</td></tr></table>
          <form>
            <label for="u">Username</label><input id="u" type="text" value="alice">
            <label for="p">Password</label><input id="p" type="password" value="hunter2">
            <input type="checkbox" aria-label="Agree" checked>
            <button aria-label="Save draft">Save</button>
          </form>
        </main></body></html>"""

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.set_content(sample_html)
                run_extract = f"({fn_src})"

                md = page.evaluate(f"(opts) => {run_extract}(opts)", {"format": "markdown"})
                self.assertTrue(md["ok"], md)
                self.assertEqual(md["selector"], "main")
                self.assertIn("# Main Heading", md["content"])
                self.assertIn("- Alpha", md["content"])
                self.assertIn("```py", md["content"])
                self.assertIn("| Col A | Col B |", md["content"])
                self.assertIn("[Docs](https://example.com/docs)", md["content"])
                self.assertIn("Catalog 230 shown", md["content"])
                self.assertIn("3D ★ Bespoke Curving", md["content"])
                self.assertIn("Hi, friend. Call f(`x`) now.", md["content"])
                self.assertIn("Username Password Save", md["content"])
                self.assertNotIn("UsernamePasswordSave", md["content"])
                self.assertNotIn("HIDDEN_SECRET", md["content"])
                self.assertNotIn("DRAWER_NOISE", md["content"])
                self.assertNotIn("SVG_NOISE", md["content"])

                txt = page.evaluate(f"(opts) => {run_extract}(opts)", {"format": "text"})
                self.assertTrue(txt["ok"], txt)
                self.assertIn("Main Heading", txt["content"])
                self.assertNotIn("HIDDEN_SECRET", txt["content"])
                self.assertNotIn("DRAWER_NOISE", txt["content"])

                a11y = page.evaluate(f"(opts) => {run_extract}(opts)", {"format": "a11y"})
                self.assertTrue(a11y["ok"], a11y)
                self.assertIn('- heading "Main Heading" [level=1]', a11y["content"])
                self.assertIn('- button "Save draft"', a11y["content"])
                self.assertIn('[checked]', a11y["content"])
                self.assertIn('value="[REDACTED]"', a11y["content"])
                self.assertNotIn("hunter2", a11y["content"])
                self.assertNotIn("HIDDEN_SECRET", a11y["content"])

                dom = page.evaluate(f"(opts) => {run_extract}(opts)", {"format": "dom"})
                self.assertTrue(dom["ok"], dom)
                self.assertIn('<button aria-label="Save draft">', dom["content"])
                self.assertIn('value="[REDACTED]"', dom["content"])
                self.assertNotIn("hunter2", dom["content"])
                self.assertNotIn("<script", dom["content"])
                self.assertNotIn("<svg", dom["content"])
                self.assertNotIn("DRAWER_NOISE", dom["content"])

                bad_sel = page.evaluate(f"(opts) => {run_extract}(opts)", {"format": "text", "selector": "[[["})
                self.assertFalse(bad_sel["ok"])
                self.assertEqual(bad_sel["error"], "invalid_selector")
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()

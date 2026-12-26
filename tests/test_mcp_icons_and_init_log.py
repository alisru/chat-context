import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from ctx import mcp_server, server

EXPECTED_PNG_URL = "https://raw.githubusercontent.com/alisru/chat-context/main/ui/icon.png"
EXPECTED_SVG_URL = "https://raw.githubusercontent.com/alisru/chat-context/main/ui/icon.svg"


class TestMcpIconsAndInitLog(unittest.TestCase):
    def test_png_dimensions_and_public_github_icons(self):
        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        png_bytes = (ui_dir / "icon.png").read_bytes()

        dims = mcp_server._get_png_dimensions(png_bytes)
        self.assertIsNotNone(dims)
        w, h = dims
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)

        icons = mcp_server._get_server_icons()
        self.assertEqual(len(icons), 2)

        png_icon, svg_icon = icons[0], icons[1]
        self.assertEqual(png_icon["mimeType"], "image/png")
        self.assertEqual(png_icon["sizes"], [f"{w}x{h}"])
        self.assertEqual(png_icon["src"], EXPECTED_PNG_URL)

        self.assertEqual(svg_icon["mimeType"], "image/svg+xml")
        self.assertEqual(svg_icon["sizes"], ["any"])
        self.assertEqual(svg_icon["src"], EXPECTED_SVG_URL)

        # Ensure returned copies cannot mutate the cache
        icons[0]["sizes"].append("999x999")
        fresh = mcp_server._get_server_icons()
        self.assertEqual(fresh[0]["sizes"], [f"{w}x{h}"])
        self.assertLess(len(json.dumps(fresh)), 512)

    def test_all_initialize_handlers_return_public_icon_urls(self):
        req = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}
        r_main = mcp_server.handle_jsonrpc(req)
        r_ro = mcp_server.handle_readonly_jsonrpc(req, {"scopes": ["canvases"]})
        r_sc = mcp_server.handle_scoped_jsonrpc(req, "chats")
        for label, resp in (("main", r_main), ("readonly", r_ro), ("scoped", r_sc)):
            icons = resp["result"]["serverInfo"]["icons"]
            self.assertEqual(len(icons), 2, label)
            self.assertEqual(icons[0]["src"], EXPECTED_PNG_URL, label)
            self.assertEqual(icons[1]["src"], EXPECTED_SVG_URL, label)

    def test_initialize_log_meta_includes_protocol_version(self):
        fake_req = SimpleNamespace(headers={}, query_params={}, client=SimpleNamespace(host="127.0.0.1"))
        payload = {
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "clientInfo": {"name": "gemini-web", "version": "1.2.3"},
            },
        }
        meta = server._mcp_call_log_meta(payload, fake_req)
        self.assertIn("protocolVersion=2025-11-25", meta)
        self.assertIn("client=gemini-web", meta)
        self.assertIn("clientVer=1.2.3", meta)

        # tools/call still works
        tc = {"method": "tools/call", "params": {"name": "search_chats", "arguments": {"mode": "hybrid"}}}
        tc_meta = server._mcp_call_log_meta(tc, fake_req, agent_id="test-agent")
        self.assertIn("tool=search_chats", tc_meta)
        self.assertIn("mode=hybrid", tc_meta)
        self.assertIn("agent=test-agent", tc_meta)

    def test_extension_gemini_mention_inline_svg_matches_ui_icon(self):
        repo_root = Path(__file__).resolve().parent.parent
        svg_text = (repo_root / "ui" / "icon.svg").read_text(encoding="utf-8")
        content_js = (repo_root / "extension" / "chrome_extension" / "content.js").read_text(encoding="utf-8")

        self.assertIn("function patchGeminiChatContextMentionIcons()", content_js)
        self.assertIn("button.at-mentions-v2-item", content_js)
        self.assertIn("img.at-mentions-v2-item-icon", content_js)
        self.assertIn("document.createElementNS(NS, tag)", content_js)
        self.assertIn("data-cc-gemini-mention-icon", content_js)

        # Ensure the three icon <path> definitions stay synced with ui/icon.svg
        for path_d in (
            "M61 20 C42 20 29 31 28 47 C19 52 17 66 24 77 C21 89 31 101 46 102 C52 107 58 108 61 105 Z",
            "M67 20 L94 20 C106 20 114 28 114 40 L114 82 C114 89 110 95 104 99 L110 114 L89 102 L67 102 Z",
            "M78 70 C88 73 97 71 103 64",
        ):
            self.assertIn(path_d, svg_text)
            self.assertIn(path_d, content_js)


if __name__ == "__main__":
    unittest.main()

import json
import unittest

from fastapi.testclient import TestClient

from ctx import help_guide, mcp_server, server


class TestHelpToolAndGuide(unittest.TestCase):
    def test_all_topics_present_and_non_empty(self):
        expected = ("quickstart", "overview", "editing", "reading", "ui", "dev_runner")
        for topic in expected:
            res = help_guide.get_help(topic)
            self.assertTrue(res["ok"], f"topic={topic} should return ok=True")
            self.assertEqual(res["topic"], topic)
            self.assertTrue(res["title"])
            self.assertTrue(res["markdown"])

    def test_all_and_unknown_topic(self):
        all_res = help_guide.get_help("all")
        self.assertTrue(all_res["ok"])
        self.assertEqual(all_res["topic"], "all")
        self.assertIn("overview", all_res["sections"])
        self.assertIn("dev_runner", all_res["sections"])
        self.assertEqual(len(all_res["index"]), len(all_res["available_topics"]))

        unk = help_guide.get_help("does_not_exist")
        self.assertFalse(unk["ok"])
        self.assertIn("available_topics", unk)
        self.assertIn("overview", unk["available_topics"])

    def test_api_help_endpoint(self):
        client = TestClient(server.app)
        r = client.get("/api/help")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["topic"], "all")

        r2 = client.get("/api/help?topic=editing")
        self.assertEqual(r2.status_code, 200)
        b2 = r2.json()
        self.assertTrue(b2["ok"])
        self.assertEqual(b2["topic"], "editing")
        self.assertIn("patch_file", b2["markdown"])

    def test_mcp_help_registration_and_dispatch(self):
        self.assertIn("help", [t["name"] for t in mcp_server.TOOLS])
        self.assertIn("help", [t["name"] for t in mcp_server.CORE_TOOLS])
        self.assertIn("help", [t["name"] for t in mcp_server.get_compact_tools()])
        self.assertIn("help", [t["name"] for t in mcp_server.get_readonly_tools({"scopes": ["canvases"]})])
        for tier in mcp_server.MCP_TIERS:
            self.assertIn("help", [t["name"] for t in mcp_server.get_scoped_tools(tier)])

        rpc = mcp_server.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "help", "arguments": {"topic": "reading"}}},
            full=True,
        )
        text = rpc["result"]["content"][0]["text"]
        payload = json.loads(text)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["topic"], "reading")
        self.assertIn("search_chats", payload["markdown"])

        ro_rpc = mcp_server.handle_readonly_jsonrpc(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "help", "arguments": {"topic": "overview"}}},
            key_rec={"scopes": ["canvases"], "workspace": "default"},
        )
        ro_payload = json.loads(ro_rpc["result"]["content"][0]["text"])
        self.assertTrue(ro_payload["ok"])
        self.assertEqual(ro_payload["topic"], "overview")


if __name__ == "__main__":
    unittest.main()

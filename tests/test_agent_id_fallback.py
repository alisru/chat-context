import unittest
from types import SimpleNamespace

from ctx import mcp_server, server


def _make_req(headers=None, query_params=None, host="127.0.0.1"):
    return SimpleNamespace(
        headers={k.lower(): v for k, v in (headers or {}).items()},
        query_params=dict(query_params or {}),
        client=SimpleNamespace(host=host),
    )


class TestAgentIdFallback(unittest.TestCase):
    def setUp(self):
        with server._MCP_SESSION_CLIENTS_LOCK:
            server._MCP_SESSION_CLIENTS.clear()

    def test_priority_chain(self):
        sid = "sess-99a3f1"
        init_payload = {
            "method": "initialize",
            "params": {"clientInfo": {"name": "gemini-web"}},
        }
        req_init = _make_req(headers={"mcp-session-id": sid, "user-agent": "test"})
        server._record_mcp_client_info(init_payload, req_init)

        # 5. Omitted when no header, query param, arg, or session match
        self.assertEqual(
            server.resolve_mcp_agent_id({"method": "tools/call", "params": {"name": "canvases", "arguments": {}}}, _make_req(headers={"mcp-session-id": "other-0000"})),
            "",
        )

        # 4. clientInfo.name + last 4 chars of Mcp-Session-Id
        self.assertEqual(
            server.resolve_mcp_agent_id({"method": "tools/call", "params": {"name": "canvases", "arguments": {}}}, _make_req(headers={"mcp-session-id": sid})),
            "gemini-web#a3f1",
        )

        # 3. ?client= overrides clientInfo
        self.assertEqual(
            server.resolve_mcp_agent_id({"method": "tools/call", "params": {"name": "canvases", "arguments": {}}}, _make_req(headers={"mcp-session-id": sid}, query_params={"client": "claude-desktop"})),
            "claude-desktop",
        )

        # 2. X-Agent-Id overrides ?client= and clientInfo
        self.assertEqual(
            server.resolve_mcp_agent_id({"method": "tools/call", "params": {"name": "canvases", "arguments": {}}}, _make_req(headers={"mcp-session-id": sid, "x-agent-id": "hdr-bot"}, query_params={"client": "claude-desktop"})),
            "hdr-bot",
        )

        # 1. Explicit arguments.agent_id overrides everything
        self.assertEqual(
            server.resolve_mcp_agent_id({"method": "tools/call", "params": {"name": "canvases", "arguments": {"agent_id": "arg-bot"}}}, _make_req(headers={"mcp-session-id": sid, "x-agent-id": "hdr-bot"}, query_params={"client": "claude-desktop"})),
            "arg-bot",
        )

    def test_inject_default_agent_id_only_for_mutation_modes(self):
        patch_args = {"mode": "patch_file", "path": "x.py"}
        out = mcp_server._inject_default_agent_id("canvases", patch_args, "gemini#a3f1")
        self.assertEqual(out["agent_id"], "gemini#a3f1")
        self.assertNotIn("agent_id", patch_args)  # does not mutate caller dict

        # Explicit agent_id preserved
        explicit = {"mode": "patch_file", "agent_id": "explicit"}
        self.assertEqual(mcp_server._inject_default_agent_id("canvases", explicit, "gemini#a3f1")["agent_id"], "explicit")

        # Never injected into read/filter modes
        for ro_mode in ("read_ledger", "list_staged", "read_file"):
            ro = {"mode": ro_mode}
            self.assertNotIn("agent_id", mcp_server._inject_default_agent_id("canvases", ro, "gemini#a3f1"))


if __name__ == "__main__":
    unittest.main()

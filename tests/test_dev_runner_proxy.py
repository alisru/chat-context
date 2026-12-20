import io
import json
import os
import unittest
import urllib.error
from unittest.mock import patch

from fastapi.testclient import TestClient

from ctx import server


class _FakeHeaders(dict):
    def get(self, k, default=None):
        for hk, hv in self.items():
            if hk.lower() == str(k).lower():
                return hv
        return default


class _FakeResp:
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        self._body = body
        self.status = status
        self.headers = _FakeHeaders(headers or {})

    def read(self, amt: int = -1):
        return self._body if amt is None or amt < 0 else self._body[:amt]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestDevRunnerProxy(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(server.app)

    def test_disabled_by_default_returns_403(self):
        cfg = {
            "dev_runner_enabled": False,
            "dev_runner_url": "http://127.0.0.1:8770/mcp",
            "dev_runner_dir": "",
            "dev_runner_token_file": "",
        }
        with patch.object(server, "_load_dev_runner_config", return_value=cfg):
            r = self.client.post("/mcp/dev", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("disabled", r.json()["error"].lower())

    def test_non_loopback_url_rejected_with_400(self):
        cfg = {
            "dev_runner_enabled": True,
            "dev_runner_url": "https://evil.example.com/mcp",
            "dev_runner_dir": "",
            "dev_runner_token_file": "",
        }
        with patch.object(server, "_load_dev_runner_config", return_value=cfg):
            r = self.client.post("/mcp/dev", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("loopback", r.json()["error"].lower())

    def test_readonly_share_key_rejected(self):
        with patch("ctx.share_keys.verify_share_key", return_value={"id": "ro1", "scopes": ["read"]}):
            r = self.client.post(
                "/mcp/dev",
                headers={"Authorization": "Bearer ctx_ro_fakekey123"},
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            )
        self.assertIn(r.status_code, (401, 403))

    def test_unauthenticated_remote_rejected(self):
        r = self.client.post(
            "/mcp/dev",
            headers={"X-Forwarded-For": "203.0.113.10"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        self.assertIn(r.status_code, (401, 403))

    def test_successful_proxy_forwarding_and_headers(self):
        cfg = {
            "dev_runner_enabled": True,
            "dev_runner_url": "http://127.0.0.1:8770/mcp",
            "dev_runner_dir": "",
            "dev_runner_token_file": "",
        }
        captured = {}

        def _fake_urlopen(req, timeout=30.0):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = req.data
            return _FakeResp(
                json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}).encode("utf-8"),
                status=200,
                headers={"Content-Type": "application/json", "Mcp-Session-Id": "dev-sess-99"},
            )

        class _FakeOpener:
            def open(self, req, timeout=30.0):
                return _fake_urlopen(req, timeout=timeout)

        def _fake_build_opener(*handlers):
            captured["handlers"] = handlers
            return _FakeOpener()

        with patch.object(server, "_load_dev_runner_config", return_value=cfg), \
             patch.dict(os.environ, {"DEV_RUNNER_TOKEN": "secret-upstream-tok"}, clear=False), \
             patch("urllib.request.build_opener", side_effect=_fake_build_opener):
            r = self.client.post(
                "/mcp/dev",
                headers={"Mcp-Session-Id": "client-sess-1", "Accept": "application/json"},
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            )

        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("mcp-session-id"), "dev-sess-99")
        self.assertEqual(r.json()["result"]["ok"], True)
        self.assertEqual(captured["url"], "http://127.0.0.1:8770/mcp")
        self.assertEqual(captured["headers"].get("authorization"), "Bearer secret-upstream-tok")
        self.assertEqual(captured["headers"].get("mcp-session-id"), "client-sess-1")
        self.assertNotIn("secret-upstream-tok", r.text)

    def test_bom_prefixed_config_parses_cleanly(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg_path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"dev_runner_enabled": True}).encode("utf-8"))
            loaded = server._load_dev_runner_config(root=Path(td))
            self.assertTrue(loaded["dev_runner_enabled"])

    def test_head_returns_200_when_enabled(self):
        cfg = {
            "dev_runner_enabled": True,
            "dev_runner_url": "http://127.0.0.1:8770/mcp",
            "dev_runner_dir": "",
            "dev_runner_token_file": "",
        }
        with patch.object(server, "_load_dev_runner_config", return_value=cfg):
            r = self.client.head("/mcp/dev")
        self.assertEqual(r.status_code, 200)

    def test_api_status_returns_200(self):
        r = self.client.get("/api/status")
        self.assertEqual(r.status_code, 200)
        self.assertIsInstance(r.json(), dict)

    def test_upstream_down_returns_502(self):
        cfg = {
            "dev_runner_enabled": True,
            "dev_runner_url": "http://127.0.0.1:8770/mcp",
            "dev_runner_dir": "",
            "dev_runner_token_file": "",
        }
        class _DownOpener:
            def open(self, req, timeout=30.0):
                raise urllib.error.URLError("connection refused")

        with patch.object(server, "_load_dev_runner_config", return_value=cfg), \
             patch("urllib.request.build_opener", return_value=_DownOpener()):
            r = self.client.post("/mcp/dev", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(r.status_code, 502)
        self.assertIn("unavailable", r.json()["error"].lower())


if __name__ == "__main__":
    unittest.main()

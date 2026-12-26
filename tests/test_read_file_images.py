import base64
import hashlib
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

from ctx import config, db, mcp_server


def _fake_png(width: int, height: int, payload: bytes = b"") -> bytes:
    """Build minimal PNG-like bytes with a valid IHDR width/height header."""
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    ihdr_chunk = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + ihdr_chunk + payload


class TestReadFileImages(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.orig_db_path = db.DB_PATH
        self.orig_cfg_path = config.CONFIG_PATH
        self.orig_share_env = os.environ.get("CHAT_CONTEXT_SHARE_KEYS_PATH")

        self.db_path = self.root / "test_img.sqlite"
        db.DB_PATH = self.db_path
        config.CONFIG_PATH = self.root / "config.json"
        os.environ["CHAT_CONTEXT_SHARE_KEYS_PATH"] = str(self.root / "share_keys.json")
        db.init_db(self.db_path)

        self.proj = self.root / "proj"
        self.proj.mkdir()
        config.save_config({"allowed_folders": [str(self.proj)]})

    def tearDown(self):
        db.DB_PATH = self.orig_db_path
        config.CONFIG_PATH = self.orig_cfg_path
        if self.orig_share_env is None:
            os.environ.pop("CHAT_CONTEXT_SHARE_KEYS_PATH", None)
        else:
            os.environ["CHAT_CONTEXT_SHARE_KEYS_PATH"] = self.orig_share_env
        self._tmp.cleanup()

    def test_single_png_returns_image_block_raw_sha256_and_skips_redaction(self):
        # Embed a secret-like ASCII token inside raw bytes to verify base64 is never passed through redact_secrets
        secret_like = b"token=AIzaSyTestSecretKeyValue1234567890"
        png_bytes = _fake_png(128, 64, payload=b"\xff\xfe\x00" + secret_like)
        fp = self.proj / "icon.png"
        fp.write_bytes(png_bytes)

        out = mcp_server._call_tool("local_dev", {"mode": "read_file", "path": str(fp)})
        self.assertEqual(out["type"], "image")
        self.assertEqual(out["mimeType"], "image/png")
        self.assertEqual(out["size_bytes"], len(png_bytes))
        self.assertEqual(out["width"], 128)
        self.assertEqual(out["height"], 64)
        self.assertEqual(out["sha256"], hashlib.sha256(png_bytes).hexdigest())
        self.assertTrue(out["image_returned"])
        self.assertFalse(out["redacted"])
        self.assertNotIn("_image_block", out)

        formatted = mcp_server._format_tool_result(out)
        self.assertNotIn("isError", formatted)
        content = formatted["content"]
        self.assertEqual(content[0]["type"], "image")
        self.assertEqual(content[0]["mimeType"], "image/png")
        self.assertEqual(base64.b64decode(content[0]["data"]), png_bytes)

        meta_json = json.loads(content[1]["text"])
        self.assertEqual(meta_json["sha256"], out["sha256"])
        self.assertNotIn("_mcp_content", meta_json)

        # _meta.chars must count text metadata, not raw base64 payload
        footer = json.loads(content[2]["text"])
        self.assertEqual(footer["_meta"]["chars"], len(content[1]["text"]))

    def test_all_supported_extensions_and_svg_stays_text(self):
        cases = {
            "a.PNG": ("image/png", _fake_png(16, 16)),
            "b.jpg": ("image/jpeg", b"\xff\xd8\xff\xe0jpgdata"),
            "c.jpeg": ("image/jpeg", b"\xff\xd8\xff\xe0jpegdata"),
            "d.webp": ("image/webp", b"RIFF\x0c\x00\x00\x00WEBPVP8 "),
            "e.gif": ("image/gif", b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"),
        }
        for fname, (expected_mime, data) in cases.items():
            fp = self.proj / fname
            fp.write_bytes(data)
            res = mcp_server._call_tool(
                "local_dev",
                {"mode": "read_file", "path": str(fp), "zoom": "outline"},
            )
            self.assertEqual(res["type"], "image", fname)
            self.assertEqual(res["mimeType"], expected_mime, fname)
            self.assertEqual(res["_mcp_content"][0]["mimeType"], expected_mime, fname)
            self.assertEqual(base64.b64decode(res["_mcp_content"][0]["data"]), data, fname)

        svg = self.proj / "logo.svg"
        svg_text = '<svg xmlns="http://www.w3.org/2000/svg"><circle cx="1" cy="1" r="1"/></svg>'
        svg.write_text(svg_text, encoding="utf-8")
        svg_res = mcp_server._call_tool("local_dev", {"mode": "read_file", "path": str(svg)})
        self.assertNotIn("_mcp_content", svg_res)
        self.assertNotEqual(svg_res.get("type"), "image")
        self.assertEqual(svg_res["content"], svg_text)

    def test_return_image_false_and_batch_hoisting_and_override(self):
        png_bytes = _fake_png(32, 32, payload=b"\x01\x02")
        jpg_bytes = b"\xff\xd8\xff\xe0hello-jpg"
        gif_bytes = b"GIF89a\x01\x00\x01\x00;"
        f_png = self.proj / "one.png"
        f_jpg = self.proj / "two.jpg"
        f_gif = self.proj / "skip.gif"
        f_py = self.proj / "code.py"
        f_png.write_bytes(png_bytes)
        f_jpg.write_bytes(jpg_bytes)
        f_gif.write_bytes(gif_bytes)
        f_py.write_text("X = 42\n", encoding="utf-8")

        # Single call with return_image=False
        meta_only = mcp_server._call_tool(
            "local_dev",
            {"mode": "read_file", "path": str(f_png), "return_image": False},
        )
        self.assertEqual(meta_only["type"], "image")
        self.assertFalse(meta_only["image_returned"])
        self.assertFalse(meta_only.get("truncated", False))
        self.assertNotIn("_mcp_content", meta_only)
        self.assertEqual(meta_only["sha256"], hashlib.sha256(png_bytes).hexdigest())

        # Batch mixing images, per-item return_image=False, and a text file
        batch = mcp_server._call_tool(
            "local_dev",
            {
                "mode": "read_file",
                "items": [
                    {"path": str(f_png)},
                    {"path": str(f_py)},
                    {"path": str(f_gif), "return_image": False},
                    {"path": str(f_jpg)},
                ],
            },
        )
        self.assertTrue(batch["batch"])
        self.assertEqual(batch["count"], 4)
        self.assertEqual(batch["files"][1]["content"], "X = 42")
        self.assertFalse(batch["files"][2]["image_returned"])
        for item in batch["files"]:
            self.assertNotIn("_image_block", item)
            self.assertNotIn("_mcp_content", item)

        content = batch["_mcp_content"]
        self.assertEqual(len(content), 3)  # 2 images + 1 JSON text summary
        self.assertEqual(content[0]["type"], "image")
        self.assertEqual(content[0]["mimeType"], "image/png")
        self.assertEqual(base64.b64decode(content[0]["data"]), png_bytes)
        self.assertEqual(content[1]["type"], "image")
        self.assertEqual(content[1]["mimeType"], "image/jpeg")
        self.assertEqual(base64.b64decode(content[1]["data"]), jpg_bytes)
        self.assertEqual(content[2]["type"], "text")
        parsed = json.loads(content[2]["text"])
        self.assertEqual(parsed["count"], 4)

        # Top-level return_image=False with per-item return_image=True override
        override = mcp_server._call_tool(
            "local_dev",
            {
                "mode": "read_file",
                "return_image": False,
                "items": [
                    {"path": str(f_png)},
                    {"path": str(f_jpg), "return_image": True},
                ],
            },
        )
        self.assertFalse(override["files"][0]["image_returned"])
        self.assertTrue(override["files"][1]["image_returned"])
        self.assertEqual(len(override["_mcp_content"]), 2)
        self.assertEqual(override["_mcp_content"][0]["mimeType"], "image/jpeg")

    def test_single_and_batch_byte_caps_keep_raw_sha256(self):
        over_2mb = _fake_png(64, 48, payload=b"\xab" * (2 * 1024 * 1024))
        f_big = self.proj / "huge.png"
        f_big.write_bytes(over_2mb)

        big_res = mcp_server._call_tool("local_dev", {"mode": "read_file", "path": str(f_big)})
        self.assertEqual(big_res["type"], "image")
        self.assertFalse(big_res["image_returned"])
        self.assertTrue(big_res["truncated"])
        self.assertIn("2MB", big_res["note"])
        self.assertEqual(big_res["width"], 64)
        self.assertEqual(big_res["height"], 48)
        self.assertEqual(big_res["sha256"], hashlib.sha256(over_2mb).hexdigest())
        self.assertNotIn("_mcp_content", big_res)
        self.assertNotIn("error", big_res)

        # Batch of three 1.5MB images exceeds 4MB batch raw cap -> first two included, third omitted
        data_a = _fake_png(10, 10, payload=b"\x11" * (int(1.5 * 1024 * 1024)))
        data_b = _fake_png(12, 12, payload=b"\x22" * (int(1.5 * 1024 * 1024)))
        data_c = _fake_png(14, 14, payload=b"\x33" * (int(1.5 * 1024 * 1024)))
        f_a = self.proj / "a_15.png"
        f_b = self.proj / "b_15.png"
        f_c = self.proj / "c_15.png"
        f_a.write_bytes(data_a)
        f_b.write_bytes(data_b)
        f_c.write_bytes(data_c)

        b_res = mcp_server._call_tool(
            "local_dev",
            {"mode": "read_file", "items": [{"path": str(f_a)}, {"path": str(f_b)}, {"path": str(f_c)}]},
        )
        self.assertTrue(b_res["files"][0]["image_returned"])
        self.assertTrue(b_res["files"][1]["image_returned"])
        self.assertFalse(b_res["files"][2]["image_returned"])
        self.assertTrue(b_res["files"][2]["truncated"])
        self.assertIn("4MB", b_res["files"][2]["note"])
        self.assertEqual(b_res["files"][0]["sha256"], hashlib.sha256(data_a).hexdigest())
        self.assertEqual(b_res["files"][1]["sha256"], hashlib.sha256(data_b).hexdigest())
        self.assertEqual(b_res["files"][2]["sha256"], hashlib.sha256(data_c).hexdigest())
        self.assertEqual(len(b_res["_mcp_content"]), 3)  # 2 images + 1 summary text

    def test_canvases_and_scoped_files_endpoint_forward_image_block(self):
        png_bytes = _fake_png(24, 24, payload=b"\xde\xad\xbe\xef")
        fp = self.proj / "scoped.png"
        fp.write_bytes(png_bytes)

        c_res = mcp_server._call_tool("canvases", {"mode": "read_file", "path": str(fp)})
        self.assertTrue(c_res["image_returned"])
        self.assertEqual(c_res["_mcp_content"][0]["type"], "image")

        rpc = mcp_server.handle_scoped_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "read_file", "arguments": {"path": str(fp)}},
            },
            tier="files",
        )
        content = rpc["result"]["content"]
        self.assertEqual(content[0]["type"], "image")
        self.assertEqual(base64.b64decode(content[0]["data"]), png_bytes)

    def test_schema_documents_read_file_return_image(self):
        tools = mcp_server.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )["result"]["tools"]
        local_dev_tool = next(t for t in tools if t["name"] == "local_dev")
        desc = local_dev_tool["inputSchema"]["properties"]["return_image"]["description"]
        self.assertIn("read_file", desc)


if __name__ == "__main__":
    unittest.main()

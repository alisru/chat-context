import tempfile
import unittest
from pathlib import Path

from ctx import control_panel, self_dev


class TestConsoleLogsMasking(unittest.TestCase):
    def test_mask_secrets_in_log_masks_query_bearer_and_exact_token(self):
        secret = "tok_super_secret_abc123"
        raw = (
            f"POST /mcp?token={secret}&mode=compact "
            f"GET /api?api_key=key_xyz789 "
            f"Authorization: Bearer bearer_secret_456 "
            f"raw={secret}"
        )
        masked = self_dev.mask_secrets_in_log(raw, api_token=secret)
        self.assertNotIn(secret, masked)
        self.assertNotIn("key_xyz789", masked)
        self.assertNotIn("bearer_secret_456", masked)
        self.assertIn("?token=[HIDDEN]", masked)
        self.assertIn("?api_key=[HIDDEN]", masked)
        self.assertIn("Authorization: Bearer [HIDDEN]", masked)

    def test_control_panel_mask_toggle(self):
        secret = "tok_toggle_9999"
        line = f"GET /mcp?token={secret}"
        self.assertNotIn(secret, control_panel.mask_log_secrets(line, api_token=secret, show_api_key=False))
        self.assertIn(secret, control_panel.mask_log_secrets(line, api_token=secret, show_api_key=True))

    def test_read_console_logs_always_masks_and_clamps(self):
        secret = "tok_file_secret_7777"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_dir = root / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            (data_dir / "api_token.txt").write_text(secret, encoding="utf-8")
            log_file = data_dir / "server_console.log"
            lines = [f"line {i} /mcp?token={secret} Authorization: Bearer b_{i}" for i in range(600)]
            log_file.write_text("\n".join(lines), encoding="utf-8")

            res = self_dev.read_console_logs(lines=9999, root_dir=root)
            self.assertTrue(res["ok"])
            self.assertEqual(res["source"], "server_console.log")
            self.assertEqual(res["line_count"], 500)
            self.assertNotIn(secret, res["text"])
            self.assertNotIn("b_599", res["text"])
            self.assertIn("?token=[HIDDEN]", res["text"])
            self.assertIn("Authorization: Bearer [HIDDEN]", res["text"])
            self.assertNotIn("lines", res)

    def test_mask_secrets_in_log_masks_cookies_share_keys_and_api_prefixes(self):
        raw = (
            "Cookie: ctx_session=sess_secret_val_123; theme=dark "
            "share=ctx_ro_abcdef1234567890 "
            "openai=sk-proj-abcdefghijklmnopqrstuvwxyz1234 "
            "google=AIzaSyDummyKeyValue1234567890abcdef"
        )
        masked = self_dev.mask_secrets_in_log(raw)
        self.assertNotIn("sess_secret_val_123", masked)
        self.assertNotIn("ctx_ro_abcdef1234567890", masked)
        self.assertNotIn("sk-proj-abcdefghijklmnopqrstuvwxyz1234", masked)
        self.assertNotIn("AIzaSyDummyKeyValue1234567890abcdef", masked)
        self.assertIn("ctx_session=[HIDDEN]", masked)
        self.assertIn("[HIDDEN_SHARE_KEY]", masked)
        self.assertIn("[HIDDEN_KEY]", masked)


if __name__ == "__main__":
    unittest.main()

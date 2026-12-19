"""Regression tests for secret redaction, read-time output masking and the scrub_secrets backfill."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ctx.ingest import redact_secrets
from ctx.mcp_server import _SECRET_MASKED_TOOLS, _mask_secrets_deep
from ctx.scrub_secrets import scrub_db

MASKED = [
    'Username & Password: Still "fakeuser12" and "Xk9fakePW"',
    "password: Xk9fakePW",
    'Password = "short1"',
    "pwd=abc123",
    "ssh login is admin / Tr0ub4dor&3",
    "the router password is hunter22",
    'the wifi password is "fake Pass 99"',
    "https://user:hunter2@example.com/path",
    "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
]
UNCHANGED = [
    "the password field is required",
    "the password is required",
    "Reset password: click the link below",
    "Forgot password? Enter your email",
    "login: click here to continue",
    "pass: the quick brown fox",
]


class TestSecretRedaction(unittest.TestCase):
    def test_secrets_are_masked(self):
        for t in MASKED:
            out = redact_secrets(t)
            self.assertNotEqual(out, t, t)
            self.assertIn("[REDACTED_SECRET]", out, t)

    def test_ui_prose_is_untouched(self):
        for t in UNCHANGED:
            self.assertEqual(redact_secrets(t), t, t)

    def test_idempotent(self):
        for t in MASKED:
            once = redact_secrets(t)
            self.assertEqual(redact_secrets(once), once)

    def test_output_masking_is_deep_and_scoped(self):
        out = _mask_secrets_deep({"results": [{"snippet": "password: Xk9fakePW"}], "n": 1})
        self.assertNotIn("Xk9fakePW", str(out))
        self.assertEqual(out["n"], 1)
        self.assertIn("search_chats", _SECRET_MASKED_TOOLS)
        self.assertNotIn("canvases", _SECRET_MASKED_TOOLS)

    def test_scrub_db_backfill(self):
        with tempfile.TemporaryDirectory() as td:
            db = str(Path(td) / "t.sqlite")
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE messages(chat_id TEXT, idx INTEGER, role TEXT, ts TEXT, text TEXT NOT NULL, PRIMARY KEY(chat_id, idx))")
            con.execute("INSERT INTO messages VALUES('c',0,'user',NULL,'password: Xk9fakePW')")
            con.execute("INSERT INTO messages VALUES('c',1,'user',NULL,'Reset password: click the link')")
            con.commit()
            con.close()
            self.assertEqual(scrub_db(db, dry_run=True), {"messages.text": 1})
            self.assertEqual(scrub_db(db), {"messages.text": 1})
            con = sqlite3.connect(db)
            texts = [r[0] for r in con.execute("SELECT text FROM messages ORDER BY idx")]
            con.close()
            self.assertEqual(texts, ["[REDACTED_SECRET]", "Reset password: click the link"])
            self.assertEqual(scrub_db(db, backup=False), {})


if __name__ == "__main__":
    unittest.main()

"""Tests for zero-LLM continue_v57 + semantic_ledger wiring into continue_chat."""
from __future__ import annotations

import sqlite3
import unittest
from datetime import datetime, timezone

from ctx.chat_continuation import ChatContinuationEngine
from ctx.continue_v57 import build_v57_packet, extract_semantic_state
from ctx.db import SCHEMA, V170_GRAPH_AND_FTS_SCHEMA
from ctx.semantic_ledger import analyze_text


def _make_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(SCHEMA)
    con.executescript(V170_GRAPH_AND_FTS_SCHEMA)
    return con


class TestContinueV57(unittest.TestCase):
    def test_semantic_ledger_dot_safe_and_flips(self) -> None:
        txt = (
            "#1U: Enabled cache_mode and drive.file scope for loader_core.js.\n"
            "#2A: Verified cache_mode working.\n"
            "#3U: Disabled cache_mode because it crashes on WebGL2. Do not touch legacy_shim.js.\n"
        )
        res = analyze_text(txt, top_k=12, summary_k=2)
        by_low = {r["low"]: r for r in res["rows"]}
        self.assertIn("drive.file", by_low)
        self.assertIn("cache_mode", by_low)
        self.assertEqual(by_low["cache_mode"]["state"], "FLIPPED")
        self.assertEqual(by_low["cache_mode"]["last"], "-")

    def test_v57_anchor_guard_flip_state_and_chrome_strip(self) -> None:
        turns = [
            (0, "user", "Log check cycle 1"),
            (1, "user", "Build Peek Explorer plugin loader with cache_mode enabled and drive.file enabled. Do not touch legacy_shim.js."),
            (2, "assistant", "WAITING_FOR_SUBAGENTS"),
            (3, "assistant", "Enabled cache_mode and drive.file in loader_core.js. Left legacy_shim.js untouched."),
            (4, "user", "Disable cache_mode, it crashes on WebGL2."),
            (5, "assistant", "Disabled cache_mode and added try/catch around WebGL2 init."),
        ] + [
            (6 + i, "assistant" if i % 2 else "user",
             f"Status update step {i}: verifying plugin loader try/catch and WebGL2 fallback behavior across windows.")
            for i in range(36)
        ]
        pkt, mode, st = build_v57_packet("Plugin Loader", turns)
        self.assertEqual(mode, "COMPRESSED_V5_7")
        self.assertIn("[START #1U]", pkt)
        self.assertNotIn("Log check cycle 1", pkt)
        self.assertIn("FLIP cache_mode:", pkt)
        self.assertIn("[STATE]", pkt)
        self.assertIn("cache_mode(-)", pkt)
        self.assertGreaterEqual(st["chrome_dropped"], 2)
        state_only = extract_semantic_state(pkt)
        self.assertTrue(state_only.startswith("[STATE] "))

    def test_engine_wiring_default_and_v57_mode(self) -> None:
        con = _make_db()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) "
            "VALUES ('c_v57', 'gemini', 'V57 Wire Test', ?, ?, 40, 'default')",
            (now, now),
        )
        turns = [
            (0, "user", "Log check cycle 0"),
            (1, "user", "Enable cache_mode and hot_reload in loader_core.js. Do not touch legacy_shim.js."),
            (2, "assistant", "Enabled cache_mode and hot_reload in loader_core.js."),
            (3, "user", "Disable cache_mode, it crashes on WebGL2."),
            (4, "assistant", "Disabled cache_mode and added WebGL2 fallback."),
        ] + [
            (5 + i, "assistant" if i % 2 else "user",
             f"Verification pass {i}: checking loader_core.js and WebGL2 fallback stability.")
            for i in range(35)
        ]
        for idx, role, txt in turns:
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c_v57', ?, ?, ?, ?)",
                (idx, role, now, txt),
            )
        con.commit()

        eng = ChatContinuationEngine(con)
        res_default = eng.continue_chat("c_v57", include_related_sessions=False)
        self.assertTrue(res_default["found"])
        self.assertEqual(res_default["engine"], "paragon")
        self.assertNotIn("v57_packet", res_default)
        self.assertEqual(res_default["v57_mode"], "COMPRESSED_V5_7")
        self.assertIn("[STATE]", res_default["semantic_state"])

        res_debug = eng.continue_chat("c_v57", include_related_sessions=False, debug=True)
        self.assertTrue(res_debug["v57_packet"].startswith("# v5.7:"))

        res_v57 = eng.continue_chat("c_v57", include_related_sessions=False, engine="v57")
        self.assertEqual(res_v57["engine"], "v57")
        self.assertEqual(res_v57["continuation_brief"], res_v57["v57_packet"])


if __name__ == "__main__":
    unittest.main()

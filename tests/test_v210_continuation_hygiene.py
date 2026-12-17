"""Regression tests for v2.10.0 continuation brief hygiene (Locked Decisions & Open Loops)."""

from __future__ import annotations

import sqlite3
import unittest
from datetime import datetime, timezone

from ctx.chat_continuation_paragon import ChatContinuationEngine
from ctx.db import SCHEMA, V170_GRAPH_AND_FTS_SCHEMA


def _make_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(SCHEMA)
    con.executescript(V170_GRAPH_AND_FTS_SCHEMA)
    return con


class TestContinuationHygieneV210(unittest.TestCase):
    def test_rejects_status_recaps_bullets_headings_and_answered_questions(self) -> None:
        con = _make_db()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace) "
            "VALUES ('c_hygiene', 'gemini', 'Chat Application Competitive Analysis', ?, ?, 10, 'default')",
            (now, now),
        )
        turns = [
            (0, "user", "Let's build and optimize our local Chat Context retrieval engine and continuation brief."),
            (
                1,
                "assistant",
                "I've fixed the 7 blockers, completed the symmetric 10-agent Gen-4 cookoff, and packaged Chat Context v2.8.0.\n"
                "Where Auto-Scribe Stores Data (.ldb vs.\n"
                "- Rank-2 Ellipsoidal Quadrupoles: Rather than treating clusters as round balls, each leaf stores its top-2 principal axes ($a_{L,0}, a_{L,1}$) to capture stretched shapes.\n"
                "- skills stores reusable SKILL.md playbooks and mirrors them across your local AI agents.\n"
                "So taking those ~35-40 dashboard tools out of the default MCP list changes nothing in the Web UI.",
            ),
            (2, "user", "Let's switch to C-SIMD 74 B/v PDX for hot vector storage and keep exact float32 rerank on disk."),
            (
                3,
                "assistant",
                "Decided: the architecture uses C-SIMD 74 B/v PDX in hot RAM with mmap float32 rerank on disk.",
            ),
            (4, "user", "Awesome, lock that in."),
            (
                5,
                "user",
                "specifically what was the code they wrote did, what was it too? was it anything new? where did it come from?",
            ),
            (
                6,
                "assistant",
                "Each agent wrote a self-contained Python benchmark module plus an optional C-SIMD kernel. "
                "Agent 7 compiled pdx_tail_simd.c to accelerate the 40-byte binary tail scan, while Agent 3 built a "
                "brand-new 3-band 360-degree Givens spectral index from scratch without copying Gen 6.",
            ),
            (
                7,
                "user",
                "hmmm, why does it take so long for the agents yet you say it takes blinding quick for the functions? is it just that they each do their experiments 1 by 1?",
            ),
            (
                8,
                "assistant",
                "Yes — the query functions themselves run in under 1 millisecond, whereas each agent spends several "
                "minutes writing code, building 250k-vector indices from scratch, waiting on the single-core benchmark "
                "lock so latency numbers stay apples-to-apples, and running ablation sweeps.",
            ),
            (
                9,
                "assistant",
                "TODO: still need to wire the TombstoneGate live deletion hook into ctx/vector_store.py before shipping v2.11.",
            ),
        ]
        for idx, role, text in turns:
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES ('c_hygiene', ?, ?, ?, ?)",
                (idx, role, now, text),
            )
        con.commit()

        res = ChatContinuationEngine(con).continue_chat("c_hygiene", include_related_sessions=False)
        self.assertTrue(res["found"])

        decisions_blob = "\n".join(res["locked_decisions"]).lower()
        # Noise that previously polluted Locked Decisions must be completely absent
        self.assertNotIn("fixed the 7 blockers", decisions_blob)
        self.assertNotIn("where auto-scribe stores data", decisions_blob)
        self.assertNotIn("rank-2 ellipsoidal quadrupoles", decisions_blob)
        self.assertNotIn("skills stores reusable", decisions_blob)
        self.assertNotIn("so taking those", decisions_blob)
        self.assertNotIn("$a_{l,0}", decisions_blob)

        # Genuine locked decisions must be present
        self.assertIn("74 b/v pdx", decisions_blob)

        # Answered informational questions must NOT remain in Open Loops
        loops_blob = "\n".join(res["open_loops"]).lower()
        self.assertNotIn("why does it take so long", loops_blob)
        self.assertNotIn("specifically what was the code", loops_blob)

        # Genuine unresolved TODO blocker MUST remain in Open Loops
        self.assertIn("tombstonegate", loops_blob)


if __name__ == "__main__":
    unittest.main()

"""End-to-end SQLite integration tests for Carbon-Resonance Topic Matcher v2.1."""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ctx.db import connect, init_db
from ctx.topic_matcher import find_related_chats_sqlite, _ABTT_CACHE


def _build_384d_sqlite_fixture(db_path: Path):
    """Populate a real Chat Context SQLite DB with anisotropic 384D embeddings & FTS5."""
    init_db(db_path)
    con = connect(db_path)

    # Clear ABTT cache between runs
    _ABTT_CACHE.update({"rev": None, "ids": [], "abtt": None, "mu": None, "pc1": None})

    rng = np.random.default_rng(2026)
    dim = 384
    global_bias = rng.normal(0, 1.0, dim)
    global_bias /= np.linalg.norm(global_bias)

    clusters = [
        "chat_context", "welfare_survey", "psochic_hegemony",
        "bible_translation", "game_engine", "solo_cooking", "solo_phone",
    ]
    topic_vecs = {}
    for c in clusters:
        v = rng.normal(0, 1.0, dim)
        v -= np.dot(v, global_bias) * global_bias
        v /= np.linalg.norm(v)
        topic_vecs[c] = v

    def mk_emb(cluster: str, drift: str | None = None, dw: float = 0.0) -> bytes:
        base = topic_vecs[cluster].copy()
        if drift and dw > 0:
            base = (1.0 - dw) * base + dw * topic_vecs[drift]
            base /= np.linalg.norm(base)
        v = 1.35 * global_bias + 0.65 * base + rng.normal(0, 0.035, dim)
        v = (v / np.linalg.norm(v)).astype(np.float32)
        return v.tobytes()

    rows = [
        ("cc_active", "gemini", "Audit and Fix Command Center v2.0",
         ["Chat Context v2.0 Command Center Architecture"],
         [
             ("Let's audit the Chat Context Command Center v2.0 local dashboard and fix the Related tab matching.", mk_emb("chat_context")),
             ("Wait what'd be the URL for my phone? ngrok gives https://tameness-lanky-tinderbox.ngrok-free.dev", mk_emb("solo_phone")),
             ("I'm getting HTTP 401 unauthorized on mobile Safari when opening the tunnel URL.", mk_emb("solo_phone")),
             ("Please don't change the API token in data/api_token.txt when packaging the zip.", mk_emb("solo_phone")),
         ]),
        ("cc_ext", "claude", "Extension artifact panel bugs",
         ["Chrome Extension Sidepanel Spec"],
         [("Reading content.js to fix the Related drawer and Whisper pill in the Chrome extension for Chat Context.", mk_emb("chat_context"))]),
        ("cc_mcp", "gemini", "MCP Server Tool Schema & Compact Router",
         ["Chat Context MCP Architecture"],
         [("Designing the local MCP server endpoints and SQLite FTS5 hybrid index for Chat Context.", mk_emb("chat_context"))]),
        ("cc_para", "gemini", "Browser Sidecar Latency & Local Recall",
         ["Desktop Conversation Memory Pipeline"],
         [("Thinking it through... When switching browser tabs, the injected sidebar takes too long to surface prior threads.", mk_emb("chat_context"))]),
        ("cc_sync", "gemini", "WAL-Safe Multi-Device Oplog Sync",
         ["Delta Oplog Sync Spec"],
         [("Implementing SQLite WAL-safe delta oplog sync for the Chat Context archive.", mk_emb("chat_context"))]),
        ("ws_active", "gemini", "Survey Grading and Optimization",
         ["The Body of Society: Community Welfare Survey (v6.16.5)"],
         [("Let's tighten the grading rubric and shorten the questionnaire flow for rural respondents.", mk_emb("welfare_survey"))]),
        ("ws_coona", "gemini", "Coonabarabran Community Survey Strategy",
         ["Coonabarabran Field Outreach Plan"],
         [("Distributing the Community Welfare Survey across Coonabarabran local groups.", mk_emb("welfare_survey"))]),
        ("ws_vercel", "gemini", "WWSUTRU Deployment and Response Analytics",
         ["WWSUTRU Vercel Architecture"],
         [("Deploying the WWSUTRU Community Welfare Survey web app to Vercel.", mk_emb("welfare_survey"))]),
        ("ph_active", "gemini", "lets talk about the psochic hegemony",
         ["Psochic Hegemony 7x7 Pillars Codex"],
         [("Mapping the 252 states of being across the 7x7x7 Psochic Hegemony moral coordinate space.", mk_emb("psochic_hegemony"))]),
        ("ph_codex", "gemini", "Etemenanki Grimoire Tome VII Audit",
         ["Etemenanki Grimoire Canonical Structure"],
         [("Auditing Tome VII Q7 Impact sections of the Etemenanki Grimoire for Psochic Hegemony alignment.", mk_emb("psochic_hegemony"))]),
        ("ph_sim", "gemini", "Idea Traversal Simulation UI",
         ["3D Yes/No Field Visualiser"],
         [("Building an interactive canvas to visualize idea trajectories through the Psochic Hegemony field.", mk_emb("psochic_hegemony"))]),
        ("ge_1", "gemini", "Audit and Fix 7x7 Weapon Matrix Command Pipeline",
         ["S.P.E.A.R. Canvas Renderer Architecture Spec"],
         [("Auditing the 7x7 weapon invariant matrix and HTML5 Canvas sprite pipeline in the 2D auto-shooter.", mk_emb("game_engine", "psochic_hegemony", 0.30))]),
        ("ge_2", "gemini", "2D Auto-Shooter Enemy Wave Spawner",
         ["S.P.E.A.R. Boss AI Spec"],
         [("Tuning bullet-hell wave curves and boss telegraph animations on the HTML5 canvas.", mk_emb("game_engine"))]),
        ("bt_1", "gemini", "Bible Translation Transformer Development",
         ["Action-Effect Translation Spec"],
         [("Gathering Koine Greek and Biblical Hebrew lexicons for action-effect Bible translation.", mk_emb("bible_translation"))]),
        ("bt_2", "gemini", "Epistemic Bible Translation Planning",
         ["Septuagint Root Mapping"],
         [("Translating ancient scripture roots by invariant action-strain-effect in Koine Greek.", mk_emb("bible_translation"))]),
        ("solo_cooking", "gemini", "Sourdough Hydration and Oven Spring",
         [],
         [("What hydration percentage gives the best open crumb in a Dutch oven at 250C?", mk_emb("solo_cooking"))]),
        ("solo_phone", "gemini", "Is there a gesture to access Gemini on my phone",
         [],
         [("How do I trigger Gemini from the corner swipe gesture on Android 15?", mk_emb("solo_phone"))]),
    ]

    for idx_c, (cid, src, title, canvases, msgs) in enumerate(rows):
        mean_emb = np.mean([np.frombuffer(e, dtype=np.float32) for _, e in msgs], axis=0)
        mean_emb = (mean_emb / np.linalg.norm(mean_emb)).astype(np.float32).tobytes()
        con.execute(
            "INSERT INTO chats (id, source, title, started, updated, n_msgs, emb) VALUES (?,?,?,?,?,?,?)",
            (cid, src, title, "2026-12-01", f"2026-12-{10 + idx_c:02d}", len(msgs), mean_emb),
        )
        for m_i, (mtxt, memb) in enumerate(msgs):
            con.execute(
                "INSERT INTO messages (chat_id, idx, role, ts, text) VALUES (?,?,?,?,?)",
                (cid, m_i, "user", "2026-12-01", mtxt),
            )
            cur = con.execute(
                "INSERT INTO chunks (chat_id, idx, text, emb) VALUES (?,?,?,?)",
                (cid, m_i, mtxt, memb),
            )
            con.execute("INSERT INTO chunks_fts(rowid, text, chat_id) VALUES (?,?,?)", (cur.lastrowid, mtxt, cid))
        for cv_i, cv_title in enumerate(canvases):
            con.execute(
                "INSERT INTO canvases (id, chat_id, title, content, type, updated) VALUES (?,?,?,?,?,?)",
                (f"{cid}_cv_{cv_i}", cid, cv_title, cv_title, "markdown", "2026-12-10"),
            )
    con.commit()
    return con


def run_tests():
    with tempfile.TemporaryDirectory() as td:
        con = _build_384d_sqlite_fixture(Path(td) / "test.sqlite")

        # 1. Tail-drifted cc_active should find all 4 chat_context siblings and zero phone/game false positives
        res_cc = find_related_chats_sqlite(con, cid="cc_active", query_text="", rev=1)
        cc_ids = {r["id"] for r in res_cc}
        print("cc_active ->", [(r["id"], r["score"], r["tier"], r["why"]["shared"][:3]) for r in res_cc])
        assert {"cc_ext", "cc_mcp", "cc_sync"}.issubset(cc_ids), f"Missing chat_context siblings: {cc_ids}"
        assert "solo_phone" not in cc_ids, f"Tail-drift leak solo_phone in {cc_ids}"
        assert "ge_1" not in cc_ids, f"False-friend leak ge_1 in {cc_ids}"

        # 1b. Querying FROM zero-lexical paraphrase cc_para ranks chat_context siblings at #1 and #2
        res_para = find_related_chats_sqlite(con, cid="cc_para", query_text="", rev=1, include_weak=True)
        print("cc_para   ->", [(r["id"], r["score"], r["tier"]) for r in res_para[:4]])
        assert {res_para[0]["id"], res_para[1]["id"]}.issubset({"cc_active", "cc_ext", "cc_mcp", "cc_sync"})

        # 2. Vague-titled ws_active should find ws_coona and ws_vercel via canvas
        res_ws = find_related_chats_sqlite(con, cid="ws_active", query_text="", rev=1)
        ws_ids = {r["id"] for r in res_ws}
        print("ws_active ->", [(r["id"], r["score"], r["tier"]) for r in res_ws])
        assert {"ws_coona", "ws_vercel"} == ws_ids, f"Expected exact welfare_survey set, got {ws_ids}"

        # 3. False-friend collision ph_active should find ph_codex + ph_sim and reject ge_1
        res_ph = find_related_chats_sqlite(con, cid="ph_active", query_text="", rev=1)
        ph_ids = {r["id"] for r in res_ph}
        print("ph_active ->", [(r["id"], r["score"], r["tier"]) for r in res_ph])
        assert {"ph_codex", "ph_sim"} == ph_ids, f"Expected exact psochic_hegemony set, got {ph_ids}"

        # 4. Small 2-chat project bt_1 -> exact bt_2
        res_bt = find_related_chats_sqlite(con, cid="bt_1", query_text="", rev=1)
        bt_ids = {r["id"] for r in res_bt}
        print("bt_1      ->", [(r["id"], r["score"], r["tier"]) for r in res_bt])
        assert bt_ids == {"bt_2"}, f"Expected exact {{bt_2}}, got {bt_ids}"

        # 5. Singleton abstention: solo_cooking and solo_phone return [] by default
        res_cook = find_related_chats_sqlite(con, cid="solo_cooking", query_text="", rev=1)
        res_phone = find_related_chats_sqlite(con, cid="solo_phone", query_text="", rev=1)
        print("solo_cooking ->", res_cook)
        print("solo_phone   ->", res_phone)
        assert res_cook == [], f"Expected [] on solo_cooking, got {res_cook}"
        assert res_phone == [], f"Expected [] on solo_phone, got {res_phone}"

        # 6. include_weak=True exposes weak tier matches for optional UI toggle
        res_cook_weak = find_related_chats_sqlite(con, cid="solo_cooking", query_text="", rev=1, include_weak=True)
        assert len(res_cook_weak) > 0 and all(r["tier"] == "weak" for r in res_cook_weak)

        con.close()
        print("ALL SQLITE INTEGRATION TESTS PASSED!")


if __name__ == "__main__":
    run_tests()

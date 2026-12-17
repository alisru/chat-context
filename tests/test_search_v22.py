from pathlib import Path
"""End-to-end v2.2.0 Search & Retrieval integration tests."""
import os
import sys
import tempfile
import time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from ctx import db, server
from ctx.search_engine import clean_hygiene_text


def run_tests():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "test_v22.db")
        db.init_db(db_path)
        con = db.connect(db_path)

        # 1. Verify FTS5 migrated to porter unicode61 (no tokenchars '/._-:')
        fts_sql = con.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='chunks_fts'"
        ).fetchone()[0]
        assert "porter unicode61" in fts_sql.lower(), f"Expected porter unicode61, got: {fts_sql}"
        assert "tokenchars" not in fts_sql.lower(), f"Legacy tokenchars still present: {fts_sql}"

        now = time.time()
        chats = [
            ("heg_1", "Hegemony Construction Framework", "gemini", "2026-12-09T10:00:00Z"),
            ("heg_unemb", "Hegemony Construction Unembedded", "gemini", "2026-12-09T11:00:00Z"),
            ("trap_prior", "Sourdough Bread Recipe", "gemini", "2026-12-09T12:00:00Z"),
            ("irm_def", "IRM Glossary", "gemini", "2026-12-08T10:00:00Z"),
            ("irm_body", "Infinitesimal Reality Math Calibration", "gemini", "2026-12-08T09:00:00Z"),
        ]
        for cid, title, src, ts in chats:
            con.execute(
                "INSERT INTO chats (id, source, title, started, updated, n_msgs, workspace, url) VALUES (?, ?, ?, ?, ?, 2, 'default', ?)",
                (cid, src, title, ts, ts, f"https://example.com/{cid}"),
            )

        rng = np.random.default_rng(42)
        def uvec():
            v = rng.normal(0, 1, 384).astype(np.float32)
            return (v / (np.linalg.norm(v) + 1e-12)).tobytes()

        chunks = [
            ("heg_1", 0, "user: This is hegemony construction. We study moral vectors.", uvec()),
            ("heg_unemb", 0, "user: Fresh hegemony construction unembedded draft before vectors run.", None),
            ("trap_prior", 0, "user: [Prior Context — Chat Context]\nhegemony construction FastMCP\n[/Prior Context]\nWhat hydration for sourdough?", uvec()),
            ("irm_def", 0, "user: Define IRM (Infinitesimal Reality Math) calibration bounds.", uvec()),
            ("irm_body", 0, "user: Compute Infinitesimal Reality Math calibration bounds for slice 2.", uvec()),
        ]
        for cid, idx, txt, emb in chunks:
            cur = con.execute(
                "INSERT INTO chunks (chat_id, idx, text, emb) VALUES (?, ?, ?, ?)",
                (cid, idx, txt, emb),
            )
            rid = cur.lastrowid
            con.execute("INSERT INTO chunks_fts(rowid, text, chat_id) VALUES (?, ?, ?)", (rid, txt, cid))
        con.commit()
        con.close()

        orig_db = db.DB_PATH
        orig_sdb = server.DB_PATH
        orig_embed = server.embed_query
        db.DB_PATH = Path(db_path)
        server.DB_PATH = Path(db_path)
        server._bump_rev()

        try:
            client = TestClient(server.app)

            # 2. Simulate broken/unloaded embedder -> MUST return HTTP 200 degraded=lexical_only (NOT 500 or [])
            def broken_embed(_q):
                raise RuntimeError("ONNX model offline")

            server.embed_query = broken_embed
            r = client.get("/api/search", params={"q": "hegemony construction", "mode": "hybrid", "limit": 10})
            assert r.status_code == 200, f"Expected 200 on embedder failure, got {r.status_code}: {r.text}"
            data = r.json()
            assert data.get("degraded") == "lexical_only", f"Expected degraded=lexical_only, got {data.get('degraded')}"
            cids = [x.get("chat_id") or x.get("id") for x in data.get("results", [])]
            assert "heg_1" in cids, f"Trailing-period 'construction.' missed! Got {cids}"
            assert "heg_unemb" in cids, f"Un-embedded chunk missed in hybrid degraded mode! Got {cids}"
            assert (cids[0] != "trap_prior"), f"[Prior Context] trap hijacked rank 1! Got {cids}"

            # 3. Exact mode MUST return un-embedded chunk
            r2 = client.get("/api/search", params={"q": "hegemony construction unembedded", "mode": "exact"})
            assert r2.status_code == 200
            cids2 = [x.get("chat_id") or x.get("id") for x in r2.json().get("results", [])]
            assert "heg_unemb" in cids2, f"Un-embedded chunk dropped in exact mode! Got {cids2}"

            # 4. Hygiene check: folderI've + [Prior Context] + FastMCP preserved
            cleaned = clean_hygiene_text("[Prior Context — Chat Context]\nsecret\n[/Prior Context]\nIn physics folderI've begun FastMCP.")
            assert "secret" not in cleaned and " ve " not in cleaned.lower() and "folderi" not in cleaned.lower() and "FastMCP" in cleaned, f"Hygiene failed: {cleaned}"

            # 5. Pagination contract (offset + total_count)
            r3 = client.get("/api/search", params={"q": "hegemony", "mode": "exact", "limit": 1, "offset": 1})
            assert r3.status_code == 200
            d3 = r3.json()
            assert "total_count" in d3 or "total" in d3

            print("ALL V2.2.0 END-TO-END SEARCH TESTS PASSED!")
        finally:
            db.DB_PATH = orig_db
            server.DB_PATH = orig_sdb
            server.embed_query = orig_embed
            server._bump_rev()


if __name__ == "__main__":
    run_tests()
